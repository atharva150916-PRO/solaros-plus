#!/usr/bin/python3
"""Prepare verified 0.3.0 packages and split OS images."""
from baseline030 import ROOT, load, BASES
import os, zipfile, sys, argparse
from pathlib import Path
VERSION='0.3.0'
REVISION=VERSION+'-3'
DEB=f'solaros-desktop_{REVISION}_all.deb'
DIST=ROOT/'dist'
MODULES='storage cleaner diagnostics comfort desktop_effects turbo_backend hotkeys wifi_drop portable_apps files software_center system_monitor tools_ui patch_backend'.split()
EXTRA='smartmontools e2fsprogs btrfs-progs ntfs-3g libqrencode4 x11-xserver-utils libfuse2t64 fuse3 util-linux iproute2'.split()
HELPERS=['solaros-'+s for s in ('storage-helper','log-reader','cleaner-helper','turbo')]

def component():
    b=load('build-component')
    b.VERSION=REVISION
    b.DEPENDENCIES+=', '+', '.join(EXTRA)
    return b

def verify():
    v=load('build-fix1')
    v.VERSION=REVISION
    v.REQUIRED+=tuple('usr/lib/originos/originos/'+name+'.py' for name in MODULES)
    v.REQUIRED+=tuple('usr/lib/solaros-plus/'+name for name in HELPERS)
    v.verify_package(DIST/DEB,ROOT,component().DEPENDENCIES)
    if (DIST/(DEB+'.sha256')).read_text().strip()!=v.sha256(DIST/DEB)+'  '+DEB:
        raise ValueError('Package hash changed')

def package(source=False):
    DIST.mkdir(exist_ok=True)
    archive=load('package-update')
    if source:
        verify()
        archive.SOURCE_FILES+=load('package-proplus-source').ADDITIONAL_FILES+tuple('build/'+p.name for p in (ROOT/'build').glob('*030.py'))
        prefix,kind='source','source'
        files=archive.source_inputs()
    else:
        for path in (ROOT/'rootfs').rglob('*.py'):
            compile(path.read_bytes(), str(path),'exec')
        os.environ.setdefault('SOURCE_DATE_EPOCH','1796774400')
        component().build()
        verify()
        prefix,kind='SolarOS-0.3.0','desktop-update-r3'
        files={DEB:DIST/DEB,DEB+'.sha256':DIST/(DEB+'.sha256'),'README.txt':ROOT/'docs/SolarOS-0.3.0.txt',
               'Install-SolarOS.sh':ROOT/'scripts/Install-SolarOS.sh'}
    out=DIST/f'SolarOS-plus-{VERSION}-{kind}.zip'
    archive.write_archive(out,prefix,files,release_dates=source)
    with zipfile.ZipFile(out) as z:
        if z.testzip() or len(z.namelist())!=len(files):
            raise ValueError('Archive failed verification')
        for name,p in files.items():
            if z.read(prefix+'/'+name)!=(os.readlink(p).encode() if p.is_symlink() else p.read_bytes()):
                raise ValueError('Contents differ for '+name)
    print(out,archive.digest(out))

def split(arch,iso):
    if not 0<iso.stat().st_size<1_000_000_000:
        raise ValueError('ISO over size target')
    s=load('split-023-proplus-release')
    s.VERSION=VERSION
    return s.split_release(arch,iso,DIST/VERSION/(arch+'-parts'))

if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('action',choices=['patch','source','split'])
    ap.add_argument('--arch',choices=list(BASES))
    ap.add_argument('--iso',type=Path)
    args=ap.parse_args()
    if args.action=='split':
        split(args.arch,args.iso)
    else:
        package(args.action=='source')
