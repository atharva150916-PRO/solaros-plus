#!/usr/bin/python3
"""Remaster the pinned Pro+ images from a disposable Debian 13 AMD64 builder."""
from pathlib import Path
import os, sys, argparse, json, shutil, tempfile
from baseline030 import BASES,media as m,ROOT
from release030 import VERSION, REVISION, DEB, MODULES, HELPERS, split, verify
m.BASES=BASES
m.COMPONENT=DEB
m.PACKAGE_VERSION=REVISION
m.VERIFY=m.VERIFY.replace("0.2.3 Pro+",VERSION).replace("0.2.3+pro1",REVISION).replace("0.2.3",VERSION)
# The large catalog is lazily loaded at runtime. Verify available candidates
# directly through python-apt to avoid materializing every package description.
m.VERIFY=m.VERIFY.replace("catalog = package_catalog.load_catalog()", """from types import SimpleNamespace
cache=apt.Cache()
candidates={p.name for p in cache if p.candidate and p.candidate.architecture in (architecture,'all')}
catalog=SimpleNamespace(architecture=apt_pkg.config.find('APT::Architecture'),packages=candidates,by_name=lambda:candidates)""")
m.VERIFY+="""
import ctypes,importlib
for mod in %r:
    importlib.import_module("originos."+mod)
for helper in %r:
    assert os.access('/usr/lib/solaros-plus/'+helper,os.X_OK)
ctypes.CDLL('libqrencode.so.4')
ctypes.CDLL('libfuse.so.2')
for tool in ('/usr/sbin/smartctl','/usr/bin/xrandr','/usr/sbin/e2fsck','/usr/bin/ntfsfix'):
    assert os.access(tool,os.X_OK),tool
assert not Path('/usr/bin/wine').exists()
""" % (MODULES,HELPERS)

class Image(m.Builder):
    def __init__(self,args):
        super().__init__(args)
        self.area=args.stage_dir or (self.ram/('build030-'+args.arch))
        self.root=self.area/'root'
        self.state_path=self.area/'state.json'
        self.output=self.ram/('SolarOS-Plus-'+VERSION+'-'+args.arch+'.iso')
        self.disk_label='SolarOS+ '+VERSION
        self.report_name='REBUILD-'+VERSION+'-'+args.arch+'.json'
        self.compression=args.compression

    def stage(self):
        m.verify_base(self.args.base,self.base)
        self.base_path=self.args.base
        self.area.mkdir()
        self.state=dict(arch=self.args.arch,base_sha256=self.base.sha256,phase='created')
        self.extract()
        cfg=self.area/'grub.cfg'
        cfg.write_text(cfg.read_text().replace('0.2.3 Pro+',VERSION).replace('0.2.3',VERSION))
        self.save('extracted')

    def dependencies(self):
        cache=self.area/'archives'
        cache.mkdir(exist_ok=True)
        options=['-o','APT::Architecture='+self.args.arch,
                 '-o','Dir::State::status='+str(self.root/'var/lib/dpkg/status'),
                 '-o','Dir::Cache::archives='+str(cache)]
        if self.args.arch=='arm64':
            options+=['-o','Dir::State::lists='+str(ROOT/'base/apt-arm64')]
        m.run(['apt-get',*m.APT_OPTIONS,*options,'--no-remove','--no-install-recommends','-y','--download-only','install',self.component])
        return sorted(cache.glob('*.deb'))

    def upgrade(self):
        if self.state['phase']!='extracted':
            return
        verify()
        if self.args.arch=='amd64' and not (self.root/'dev/null').exists():
            (self.root/'dev').mkdir(exist_ok=True)
            (self.root/'dev/null').touch()
            (self.root/'dev/null').chmod(0o666)
        if self.guest(['dpkg','--print-architecture'],capture=True).stdout.strip()!=self.args.arch:
            raise RuntimeError('Incorrect target architecture')
        if self.guest(['/usr/sbin/plymouth-set-default-theme'],capture=True).stdout.strip()!='originos':
            raise RuntimeError('Incorrect boot theme')
        deps=self.dependencies()
        tmp=self.root/'tmp'
        tmp.mkdir(exist_ok=True)
        tmp.chmod(0o1777)
        policy=self.root/'usr/sbin/policy-rc.d'
        backup=policy.with_name(policy.name+'.solaros-023-fix1-backup')
        if policy.exists() or policy.is_symlink():
            if backup.exists() or backup.is_symlink():
                raise RuntimeError('Conflicting policy backup')
            policy.rename(backup)
        policy.write_text(m.GUARD)
        policy.chmod(0o755)
        try:
            with tempfile.TemporaryDirectory(dir=tmp) as td:
                folder=Path(td)
                folder.chmod(0o755)
                paths=[]
                for i,src in enumerate([*deps,self.component]):
                    target=folder/f'solar{i}.deb'
                    shutil.copyfile(src,target)
                    target.chmod(0o644)
                    paths.append('/tmp/'+folder.name+'/'+target.name)
                apt=['/usr/bin/apt-get',*m.APT_OPTIONS,'-o','Dir::Etc::sourcelist=/dev/null','-o','Dir::Etc::sourceparts=-','--no-remove','--no-install-recommends']
                plan=self.guest([*apt,'-s','install',*paths],capture=True).stdout
                print(plan,flush=True)
                if any(line.startswith(('Remv ','Purg ')) for line in plan.splitlines()):
                    raise RuntimeError('Removal in plan')
                self.guest([*apt,'-y','install',*paths])
            audit=self.guest(['dpkg','--audit'],capture=True).stdout.strip()
            if audit:
                raise RuntimeError(audit)
            self.guest(['/usr/sbin/ldconfig'])
            self.guest(['/usr/lib/originos/solaros-system-defaults','/'])
            for name in ('smartd.service','smartmontools.service'):
                link=self.root/'etc/systemd/system/multi-user.target.wants'/name
                if link.is_symlink() and Path(os.readlink(link)).name in ('smartd.service','smartmontools.service'):
                    link.unlink()
            control=self.area/'component-control'
            m.run(['dpkg-deb','--control',self.component,control])
            checks=self.guest(['/usr/bin/env','PYTHONPATH=/usr/lib/originos','/usr/bin/python3','-c',m.VERIFY,m.sha(control/'preinst'),self.args.arch],capture=True).stdout
            (ROOT/'build'/('target030-'+self.args.arch+'.json')).write_text(checks)
            for src in (ROOT/'rootfs/usr/lib/originos/originos').glob('*.py'):
                if m.sha(src)!=m.sha(self.root/src.relative_to(ROOT/'rootfs')):
                    raise RuntimeError('Installed source differs: '+src.name)
            version,kernel,initrd=m.latest_kernel(self.root,self.args.arch)
            if not kernel.stat().st_size or not initrd.stat().st_size:
                raise RuntimeError('Missing boot files')
        finally:
            m.restore_service_guard(self.root)
        self.save('upgraded',kernel_version=version)

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('arch',choices=list(BASES))
    parser.add_argument('--stage-dir',type=Path)
    parser.add_argument('--stage',action='store_true')
    parser.add_argument('--proot',type=Path,default=ROOT/'base/proot-src/src/proot')
    parser.add_argument('--jobs',type=int,choices=range(1,5),default=2)
    parser.add_argument('--compression',choices=('xz','zstd'),default='xz')
    args=parser.parse_args()
    args.work,args.scratch=ROOT,Path('/image-build')
    args.base=ROOT/'base'/BASES[args.arch].name
    args.resume,args.keep_root=True,False
    args.qemu=Path('/usr/bin/qemu-aarch64')
    if os.getuid()!=0 or not args.scratch.is_mount():
        parser.error('Use an isolated disposable builder with /image-build mounted')
    obj=Image(args)
    if not obj.area.exists():
        obj.stage()
    if args.stage:
        return
    obj.state=json.loads(obj.state_path.read_bytes())
    if obj.state['phase']=='extracted':
        obj.save('extracted',component_sha256=m.sha(obj.component))
    if obj.prepare():
        obj.upgrade()
        obj.pack()
    split(args.arch,obj.output)

if __name__=='__main__':
    main()
