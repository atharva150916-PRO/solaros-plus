#!/usr/bin/python3
"""Update the verified ARM64 base under QEMU user emulation, then rebuild UEFI ISO.

Run inside solaros-plus-builder. Requires extracted base and a current native
PRoot with faccessat2 support, pinned to commit in arm64-proot-source.txt.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

WORK=Path('/work')
RAM=Path('/image-build/arm64')
ROOT=RAM/'root'
BASE=RAM/'base.iso'
OUTPUT=RAM/'SolarOS-Plus-0.2.2-preview-arm64.iso'
DEB=WORK/'dist/solaros-desktop_0.2.2_all.deb'
PROOT=Path('/image-build/proot-src/src/proot')
KERNEL='6.12.115+deb13.1-arm64'
BASE_SHA='f07874d320302695ae3bf68ac20bc36bb6284062c03eefe47cff18762f6c8c9c'


def run(args,**kwargs):
    print('+',*map(str,args),flush=True)
    return subprocess.run(list(map(str,args)),check=True,**kwargs)


def guest(args,**kwargs):
    return run([PROOT,'-0','-q','/usr/bin/qemu-aarch64','-r',ROOT,
                '-b','/dev','-b','/proc','-b','/sys','-b','/etc/resolv.conf',
                '-w','/',*args],**kwargs)


def sha(path):
    with path.open('rb') as stream:return hashlib.file_digest(stream,'sha256').hexdigest()


def main():
    if OUTPUT.exists():raise RuntimeError('Refusing to overwrite a completed ARM image')
    if sha(BASE)!=BASE_SHA:raise RuntimeError('ARM64 base checksum mismatch')
    if guest(['/usr/bin/dpkg','--print-architecture'],capture_output=True,text=True).stdout.strip()!='arm64':
        raise RuntimeError('Wrong target architecture')
    if guest(['/usr/sbin/plymouth-set-default-theme'],capture_output=True,text=True).stdout.strip()!='originos':
        raise RuntimeError('PRoot theme access check failed')
    env=dict(os.environ,ORIGINOS_IMAGE_BUILD='1',DEBIAN_FRONTEND='noninteractive')
    policy=ROOT/'usr/sbin/policy-rc.d'
    policy.write_text('#!/bin/sh\nexit 101\n');policy.chmod(0o755)
    shutil.copyfile(DEB,ROOT/'tmp/solaros-plus.deb')
    guest(['/usr/bin/apt-get','-o','APT::Update::Error-Mode=any','-o','Acquire::Retries=1','-o','Acquire::http::Timeout=30','update'],env=env)
    guest(['/usr/bin/apt-get','-y','--no-remove','--no-install-recommends','install',
           '/tmp/solaros-plus.deb','open-vm-tools-desktop'],env=env)
    guest(['/usr/bin/dpkg','--audit'],env=env)
    guest(['/usr/sbin/ldconfig'],env=env)
    guest(['/usr/lib/originos/solaros-system-defaults','/'],env=env)
    guest(['/usr/bin/python3','-c',
           'from pathlib import Path; import re; '
           'assert re.search(r"^ID=solaros$", Path("/etc/os-release").read_text(), re.M), '
           '"SolarOS release identity was not applied"'],env=env)
    guest(['/usr/bin/env','PYTHONPATH=/usr/lib/originos','QT_QPA_PLATFORM=offscreen',
           '/usr/bin/python3','-c',
           'from PyQt5.QtWidgets import QApplication; import originos; a=QApplication([]); '
           'assert originos.__version__=="0.2.2"; print("ARM64 Qt and SolarOS+ imports passed")'],env=env)
    policy.unlink()
    (ROOT/'tmp/solaros-plus.deb').unlink()
    guest(['/usr/sbin/update-initramfs','-u','-k',KERNEL],env=env)
    initrd=ROOT/('boot/initrd.img-'+KERNEL)
    check=guest(['/usr/bin/lsinitramfs','/boot/'+initrd.name],capture_output=True,text=True,env=env).stdout
    for marker in ('themes/originos/wordmark.png','themes/originos/originos.script',KERNEL):
        if marker not in check:raise RuntimeError('Missing ARM64 initramfs content: '+marker)
    (WORK/'build/arm64-initramfs-contents.txt').write_text(check)
    packages=guest(['/usr/bin/dpkg-query','-W','-f=${Package} ${Version}\n'],capture_output=True,text=True,env=env).stdout
    (RAM/'filesystem.packages').write_text(packages)
    for path in (ROOT/'var/cache/apt/archives').glob('*.deb'):path.unlink()
    for name in ('var/log/apt/history.log','var/log/apt/term.log','var/log/dpkg.log'):
        path=ROOT/name
        if path.exists():path.write_text('')
    (ROOT/'etc/machine-id').write_text('')
    size=sum(p.stat().st_size for p in ROOT.rglob('*') if p.is_file() and not p.is_symlink())
    (RAM/'filesystem.size').write_text(str(size)+'\n')
    (RAM/'disk-info').write_text('SolarOS+ 0.2.2 Preview — Debian 13 — arm64\n')
    grub=(RAM/'grub.cfg').read_text().replace('Start SolarOS"','Start SolarOS+"').replace('SolarOS —','SolarOS+ —')
    (RAM/'grub.cfg').write_text(grub)
    squash=RAM/'filesystem.squashfs'
    run(['mksquashfs',ROOT,squash,'-noappend','-comp','xz','-b','1M',
         '-processors','2','-mem','512M','-no-progress'])
    run(['xorriso','-indev',BASE,'-outdev',OUTPUT,'-boot_image','any','replay',
         '-volid','SOLAROS_PLUS_ARM64','-overwrite','on',
         '-map',squash,'/live/filesystem.squashfs',
         '-map',initrd,'/live/initrd.img',
         '-map',RAM/'filesystem.packages','/live/filesystem.packages',
         '-map',RAM/'filesystem.size','/live/filesystem.size',
         '-map',RAM/'grub.cfg','/boot/grub/grub.cfg',
         '-map',RAM/'disk-info','/.disk/info','-commit','-end'])
    OUTPUT.chmod(0o644)
    digest=sha(OUTPUT)
    checksum=OUTPUT.with_name(OUTPUT.name+'.sha256')
    checksum.write_text(digest+'  '+OUTPUT.name+'\n');checksum.chmod(0o644)
    (WORK/'build/ARM64-IMAGE-BUILD.json').write_text(json.dumps({
        'base_sha256':BASE_SHA,'iso':OUTPUT.name,'bytes':OUTPUT.stat().st_size,
        'sha256':digest,'kernel':KERNEL,'architecture':'arm64',
        'component_sha256':sha(DEB)},indent=2)+'\n')
    print('BUILT',OUTPUT,OUTPUT.stat().st_size,digest,flush=True)


if __name__=='__main__':main()
