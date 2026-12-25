#!/usr/bin/python3
"""Finish the verified recovered AMD64 ISO inside the private builder.

Requires the extracted root/dependencies at /image-build/root. Large temporary
files stay on executable tmpfs; only the final image is written to /work/dist.
"""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

WORK=Path('/work')
RAM=Path('/image-build')
ROOT=RAM/'root'
BASE=WORK/'build/SolarOS-0.1.2-dualboot-amd64.iso'
OUTPUT=WORK/'dist/SolarOS-Plus-0.2.2-preview-amd64.iso'
DEB=WORK/'dist/solaros-desktop_0.2.2_all.deb'
BASE_SHA='64892e21b1d99dfea5db38795256c5df3205304049c90349f137786dc3ff58a7'


def run(args,**kwargs):
    print('+',*map(str,args),flush=True)
    return subprocess.run(list(map(str,args)),check=True,**kwargs)


def guest(args,**kwargs):
    # Native chroot is available on executable tmpfs. PRoot does not translate
    # modern faccessat2 readability checks here, causing Plymouth's theme picker
    # to fall back incorrectly even though the selected theme exists.
    return run(['chroot',ROOT,*args],**kwargs)


def sha(path):
    digest=hashlib.sha256()
    with path.open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):digest.update(block)
    return digest.hexdigest()


def main():
    if OUTPUT.exists():raise RuntimeError('Refusing to overwrite an existing release image')
    if sha(BASE)!=BASE_SHA:raise RuntimeError('Base image checksum mismatch')
    env=dict(os.environ,ORIGINOS_IMAGE_BUILD='1',DEBIAN_FRONTEND='noninteractive')
    policy=ROOT/'usr/sbin/policy-rc.d'
    policy.write_text('#!/bin/sh\nexit 101\n');policy.chmod(0o755)
    shutil.copyfile(DEB,ROOT/'tmp/solaros-plus.deb')
    guest(['/usr/bin/apt-get','-o','APT::Update::Error-Mode=any','update'],env=env)
    guest(['/usr/bin/apt-get','-y','--no-remove','--no-install-recommends',
           'install','/tmp/solaros-plus.deb'],env=env)
    guest(['/usr/bin/dpkg','--audit'])
    guest(['/usr/sbin/ldconfig'])
    guest(['/usr/lib/originos/solaros-system-defaults','/'])
    guest(['/usr/bin/python3','-c',
           'from pathlib import Path; import re; '
           'assert re.search(r"^ID=solaros$", Path("/etc/os-release").read_text(), re.M), '
           '"SolarOS release identity was not applied"'])
    # The build-only service guard must never disable real installed services.
    (ROOT/'usr/sbin/policy-rc.d').unlink(missing_ok=True)
    (ROOT/'tmp/solaros-plus.deb').unlink(missing_ok=True)
    guest(['/usr/sbin/update-initramfs','-u','-k','6.12.115+deb13.1-amd64'])
    initrd=ROOT/'boot/initrd.img-6.12.115+deb13.1-amd64'
    check=run(['lsinitramfs',initrd],capture_output=True,text=True).stdout if shutil.which('lsinitramfs') else guest(
        ['/usr/bin/lsinitramfs','/boot/'+initrd.name],capture_output=True,text=True).stdout
    for marker in ('themes/originos/wordmark.png','themes/originos/originos.script','6.12.115+deb13.1-amd64'):
        if marker not in check:raise RuntimeError('Missing initramfs asset: '+marker)
    (WORK/'build/initramfs-contents.txt').write_text(check)
    # Clear only build cache and identity; retain signed APT indexes for usability.
    for path in (ROOT/'var/cache/apt/archives').glob('*.deb'):path.unlink()
    for name in ('var/log/apt/history.log','var/log/apt/term.log','var/log/dpkg.log'):
        path=ROOT/name
        if path.exists():path.write_text('')
    (ROOT/'etc/machine-id').write_text('')
    packages=guest(['/usr/bin/dpkg-query','-W','-f=${Package} ${Version}\n'],capture_output=True,text=True).stdout
    (RAM/'filesystem.packages').write_text(packages)
    size=sum(p.stat().st_size for p in ROOT.rglob('*') if p.is_file() and not p.is_symlink())
    (RAM/'filesystem.size').write_text(str(size)+'\n')
    (RAM/'disk-info').write_text('SolarOS+ 0.2.2 Preview — Debian 13 — amd64\n')
    grub=(RAM/'grub.cfg').read_text().replace('Start SolarOS"','Start SolarOS+"').replace('SolarOS —','SolarOS+ —')
    (RAM/'grub.cfg').write_text(grub)
    squash=RAM/'filesystem.squashfs'
    run(['mksquashfs',ROOT,squash,'-noappend','-comp','xz','-b','1M',
         '-processors','2','-mem','512M','-no-progress'])
    run(['xorriso','-indev',BASE,'-outdev',OUTPUT,'-boot_image','any','replay',
         '-volid','SOLAROS_PLUS_AMD64','-overwrite','on',
         '-map',squash,'/live/filesystem.squashfs',
         '-map',initrd,'/live/initrd.img',
         '-map',RAM/'filesystem.packages','/live/filesystem.packages',
         '-map',RAM/'filesystem.size','/live/filesystem.size',
         '-map',RAM/'grub.cfg','/boot/grub/grub.cfg',
         '-map',RAM/'disk-info','/.disk/info','-commit','-end'])
    OUTPUT.chmod(0o644)
    digest=sha(OUTPUT)
    OUTPUT.with_name(OUTPUT.name+'.sha256').write_text(digest+'  '+OUTPUT.name+'\n')
    print('BUILT',OUTPUT,OUTPUT.stat().st_size,digest,flush=True)


if __name__=='__main__':main()
