#!/usr/bin/env python3
"""Rebuild the verified SolarOS+ 0.2.3 AMD64 image as SolarOS+ 0.2.3 Pro+.

Run inside the image builder with the project at /work and executable tmpfs at
/image-build. Full new ISOs stay in tmpfs; this script never replaces old media
or publishes split parts. The ARM build requires the reviewed modern PRoot.
"""
import argparse
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

VERSION = "0.2.3"
PACKAGE_VERSION = "0.2.3+pro1"
COMPONENT = "solaros-desktop_0.2.3+pro1_all.deb"
BASE_VERSION = "0.2.3"
CHUNK = 1024 * 1024
PART_LIMIT = 100 * CHUNK


@dataclass(frozen=True)
class Base:
    name: str
    size: int
    sha256: str


BASES = {
    "amd64": Base("SolarOS-Plus-0.2.3-amd64.iso", 946470912,
                  "1d4ae08a64c0f6666f9fee92462bfd80b4f8ffda3b2e65b76e30d739e79e0c29"),
    "arm64": Base("SolarOS-Plus-0.2.2-preview-arm64.iso", 822018048,
                  "841383ca781e5ce282b667a91220c9a851559748e27801779de46a51cebe1e4d"),
}
APT_OPTIONS = ["-o", "Acquire::Retries=2", "-o", "Acquire::http::Timeout=30",
               "-o", "Acquire::https::Timeout=30", "-o", "Acquire::Check-Valid-Until=true",
               "-o", "Acquire::AllowInsecureRepositories=false",
               "-o", "Acquire::AllowWeakRepositories=false",
               "-o", "Acquire::AllowDowngradeToInsecureRepositories=false",
               "-o", "Acquire::https::Verify-Peer=true", "-o", "Acquire::https::Verify-Host=true",
               "-o", "APT::Get::AllowUnauthenticated=false",
               "-o", "APT::Get::allow-Downgrades=false",
               "-o", "APT::Get::allow-Remove-Essential=false",
               "-o", "APT::Get::allow-Change-Held-Packages=false",
               "-o", "Dpkg::Options::=--force-confold"]
GUARD = "#!/bin/sh\n# SolarOS incremental image-build service guard\nexit 101\n"


def run(arguments, *, capture=False, env=None):
    arguments = list(map(str, arguments))
    print("+", *arguments, flush=True)
    result = subprocess.run(arguments, check=False, env=env, text=True,
                            stdout=subprocess.PIPE if capture else None,
                            stderr=subprocess.STDOUT if capture else None)
    if result.returncode:
        if capture:
            print(result.stdout, file=sys.stderr, flush=True)
        raise subprocess.CalledProcessError(result.returncode, arguments)
    return result


def sha(path):
    value = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(CHUNK), b""):
            value.update(block)
    return value.hexdigest()


def regular(path):
    return stat.S_ISREG(Path(path).lstat().st_mode)


def verify_base(path, base):
    if not regular(path) or path.stat().st_size != base.size or sha(path) != base.sha256:
        raise RuntimeError("Baseline size/SHA256 mismatch: " + str(path))


def read_parts_manifest(path, base):
    if not regular(path) or not 0 < path.stat().st_size <= 65536:
        raise RuntimeError("Invalid baseline parts manifest file")
    lines = path.read_text(encoding="ascii").splitlines()
    identity = "ISO %s %d %s" % (base.name, base.size, base.sha256)
    if len(lines) < 3 or lines[0] != "SOLAROS-ISO-PARTS 1" or lines[1] != identity:
        raise RuntimeError("Baseline parts manifest identity does not match the pinned release")
    parts = []
    for index, line in enumerate(lines[2:], 1):
        fields = line.split()
        name = base.name + ".part%03d" % index
        if (index > 999 or len(fields) != 4 or fields[:2] != ["PART", name]
                or not re.fullmatch(r"[1-9][0-9]{0,14}", fields[2])
                or not re.fullmatch(r"[0-9a-fA-F]{64}", fields[3])):
            raise RuntimeError("Malformed or noncontiguous baseline part entry")
        length = int(fields[2])
        if length > PART_LIMIT:
            raise RuntimeError("A baseline part exceeds the published 100 MiB limit")
        parts.append((name, length, fields[3].lower()))
    if sum(part[1] for part in parts) != base.size:
        raise RuntimeError("Baseline parts do not total the pinned ISO size")
    return parts


def reconstruct_base(base, parts_dir, destination):
    destination, parts_dir = Path(destination), Path(parts_dir)
    if destination.exists() or destination.is_symlink():
        verify_base(destination, base)
        return destination
    parts = read_parts_manifest(parts_dir / (Path(base.name).stem + ".manifest.txt"), base)
    temporary = destination.with_name(destination.name + ".building")
    if temporary.exists():
        raise RuntimeError("An unfinished baseline assembly exists: " + str(temporary))
    complete = hashlib.sha256()
    try:
        with temporary.open("xb") as output:
            for name, length, expected in parts:
                path = parts_dir / name
                if not regular(path) or path.stat().st_size != length:
                    raise RuntimeError("Baseline part type/size mismatch: " + name)
                digest = hashlib.sha256()
                count = 0
                with path.open("rb") as source:
                    for block in iter(lambda: source.read(CHUNK), b""):
                        count += len(block)
                        if count > length:
                            raise RuntimeError("Baseline part grew while being read: " + name)
                        output.write(block)
                        complete.update(block)
                        digest.update(block)
                if count != length or digest.hexdigest() != expected:
                    raise RuntimeError("Baseline part SHA256 mismatch: " + name)
        if complete.hexdigest() != base.sha256:
            raise RuntimeError("Reassembled baseline ISO SHA256 mismatch")
        os.link(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)
    return destination


def baseline_parts(work, arch):
    if arch not in BASES:
        raise ValueError("Unsupported baseline architecture")
    return Path(work) / "dist" / BASE_VERSION / (arch + "-downloads")


def iso_live_paths(grub):
    kernels, initrds = set(), set()
    for line in grub.splitlines():
        fields = line.strip().split()
        if not fields or fields[0].startswith("#"):
            continue
        if fields[0] in ("linux", "linuxefi") and len(fields) >= 2:
            kernels.add(fields[1])
        if fields[0] in ("initrd", "initrdefi"):
            if len(fields) != 2:
                raise RuntimeError("Multiple or missing initrd paths need an explicit mapping")
            initrds.add(fields[1])
    if len(kernels) != 1 or len(initrds) != 1:
        raise RuntimeError("Expected one shared live kernel/initrd pair in the baseline GRUB menu")
    result = next(iter(kernels)), next(iter(initrds))
    for value in result:
        if (not re.fullmatch(r"/live/[A-Za-z0-9._/-]+", value)
                or ".." in Path(value).parts or "//" in value):
            raise RuntimeError("Unsafe or unsupported live boot path: " + value)
    return result


def latest_kernel(root, arch):
    candidates = []
    for kernel in (Path(root) / "boot").glob("vmlinuz-*-" + arch):
        version = kernel.name.removeprefix("vmlinuz-")
        initrd = kernel.with_name("initrd.img-" + version)
        modules = Path(root) / "lib/modules" / version
        if kernel.is_file() and initrd.is_file() and modules.is_dir():
            key = [(0, int(item)) if item.isdigit() else (1, item)
                   for item in re.split(r"([0-9]+)", version)]
            candidates.append((key, version, kernel, initrd))
    if not candidates:
        raise RuntimeError("No matching installed kernel, initrd and modules for " + arch)
    _, version, kernel, initrd = max(candidates)
    return version, kernel, initrd


def boot_platforms(report):
    return set(re.findall(r"El Torito boot img\s*:\s*\d+\s+(BIOS|UEFI)\b", report))


def restore_service_guard(root):
    policy = Path(root) / "usr/sbin/policy-rc.d"
    backup = policy.with_name(policy.name + ".solaros-023-fix1-backup")
    if policy.is_file() and not policy.is_symlink() and policy.read_text() == GUARD:
        policy.unlink()
    if backup.exists() or backup.is_symlink():
        if policy.exists() or policy.is_symlink():
            raise RuntimeError("Refusing to replace an unexpectedly changed service guard")
        backup.rename(policy)


VERIFY = r'''
import hashlib, importlib.util, json, os, re, shlex, subprocess, sys
from pathlib import Path
import originos
from originos import desktop_entries, login_integration, package_catalog, update_backend
release = {}
for line in Path('/etc/os-release').read_text().splitlines():
    if '=' in line and not line.startswith('#'):
        key, value = line.split('=', 1)
        words = shlex.split(value)
        if len(words) == 1: release[key] = words[0]
assert release.get('ID') == 'solaros', release
assert release.get('VERSION_ID') == '0.2.3', release
assert originos.__version__ == '0.2.3 Pro+'
assert Path(desktop_entries.__file__).is_file()
record = subprocess.check_output(['/usr/bin/dpkg-query','-W','-f=${db:Status-Status} ${Version}','solaros-desktop'], text=True)
assert record.strip() == 'installed 0.2.3+pro1', record
preinst = Path('/var/lib/dpkg/info/solaros-desktop.preinst')
assert hashlib.sha256(preinst.read_bytes()).hexdigest() == sys.argv[1], 'Wrong installed preinst'
assert os.access(preinst, os.X_OK)
architecture = subprocess.check_output(['/usr/bin/dpkg','--print-architecture'], text=True).strip()
assert architecture == sys.argv[2], (architecture, sys.argv[2])
# Exercise the original Trixie APT simulation failure in both update surfaces.
plan = update_backend.parse_simulation('Inst fixture [1.0] (1.1 Debian:13/stable [%s])' % architecture)
assert len(plan) == 1 and plan[0]['architecture'] == architecture, plan
for name in ('accounts_backend', 'accounts_ui', 'greeter', 'login_integration',
             'installer_accounts', 'installer_accounts_ui', 'usb_backend', 'usb_manager', 'trash'):
    spec = importlib.util.find_spec('originos.' + name)
    assert spec and spec.origin and Path(spec.origin).is_file(), name
    compile(Path(spec.origin).read_text(), spec.origin, 'exec')
for name in ('solaros-accounts-helper', 'solaros-login-grant', 'solaros-greeter', 'solaros-usb-helper'):
    assert os.access('/usr/lib/solaros-plus/' + name, os.X_OK), name
import apt, apt_pkg, gi, yaml
gi.require_version('Gtk', '3.0')
gi.require_version('LightDM', '1')
from gi.repository import Gtk, LightDM
catalog = package_catalog.load_catalog()
assert catalog.architecture == architecture, catalog.architecture
assert len(catalog.packages) >= 13000, 'Debian catalogue is empty or incomplete: %d packages' % len(catalog.packages)
available = catalog.by_name()
assert all(name in available for name in ('vlc', 'gimp', 'libreoffice', 'bash')), 'Missing expected Debian candidates'
pam = Path('/etc/pam.d/lightdm').read_text()
assert pam.count(login_integration.PAM_LINE) == 1, 'Missing/duplicate login-grant PAM rule'
assert pam.index(login_integration.PAM_LINE) < pam.index('@include common-auth'), 'Grant must precede normal password auth'
assert '@include common-account' in pam and '@include common-session' in pam, 'Normal PAM account/session checks must remain'
assert 'solaros-login-grant' not in Path('/etc/pam.d/lightdm-autologin').read_text(), 'No grants in autologin'
account_pam = Path('/etc/pam.d/solaros-accounts').read_text()
assert '@include common-auth' in account_pam and '@include common-account' in account_pam
assert Path('/usr/share/xgreeters/solaros-greeter.desktop').is_file()
greeter = Path('/etc/lightdm/lightdm.conf.d/35-solaros-accounts.conf').read_text()
assert re.search(r'^greeter-session=solaros-greeter$', greeter, re.M)
for policy in Path('/usr/share/polkit-1/actions').glob('*.policy'):
    assert 'solaros-login-grant' not in policy.read_text(), 'PAM grant must not be a pkexec action'
# An image upgrade must never initialize the live account's emergency skip.
account_state = Path('/var/lib/solaros-accounts')
assert not account_state.is_symlink()
assert not account_state.exists() or not any(account_state.iterdir()), 'Recovery records/eligibility must never ship in live media'
assert not Path('/run/solaros-installer/accounts.json').exists(), 'Installer secrets/plan must never ship'
calamares = yaml.safe_load(Path('/etc/calamares/settings.conf').read_text())
assert login_integration.MODULE_PATH in calamares.get('modules-search', []), 'Missing Calamares account module search path'
stages = [stage['exec'] for stage in calamares['sequence'] if isinstance(stage, dict) and isinstance(stage.get('exec'), list)]
users_stage = next(jobs for jobs in stages if any(isinstance(job, str) and job.split('@', 1)[0] == 'users' for job in jobs))
users_index = next(i for i, job in enumerate(users_stage) if isinstance(job, str) and job.split('@', 1)[0] == 'users')
assert users_stage[users_index + 1] == 'solarosaccounts', 'Account job must follow target users creation'
assert Path('/usr/lib/solaros-plus/calamares/solarosaccounts/main.py').is_file()

assert Path('/usr/lib/solaros-plus/calamares/solaroslogin/main.py').is_file()
all_jobs = [job for jobs in stages for job in jobs]
assert all_jobs.index('solaroslogin') > all_jobs.index('displaymanager')
assert all_jobs.index('solaroslogin') < all_jobs.index('umount')
effective = subprocess.check_output(['/usr/sbin/lightdm','--show-config'], text=True, stderr=subprocess.STDOUT)
assert re.search(r'greeter-session[ \t]*=[ \t]*solaros-greeter', effective), effective
assert not re.search(r'greeter-session[ \t]*=[ \t]*lightdm-gtk-greeter', effective), effective
from originos import profile_backend, clamav_defaults
for helper in ('solaros-profile-helper','solaros-login-config'):
    assert os.access('/usr/lib/solaros-plus/' + helper, os.X_OK), helper
for unit in clamav_defaults.AUTOMATIC_UNITS:
    link = Path('/etc/systemd/system') / unit
    assert link.is_symlink() and os.readlink(link) == '/dev/null', unit
assert not Path('/var/lib/solaros-profiles').exists(), 'Never ship personal photo caches in live images'

for executable in ('/usr/bin/udisksctl', '/usr/bin/gdbus', '/usr/bin/clamscan', '/usr/bin/freshclam', '/usr/sbin/mkfs.vfat', '/usr/sbin/mkfs.exfat'):
    assert os.access(executable, os.X_OK), executable
partition = Path('/etc/calamares/modules/partition.conf').read_text()
assert re.search(r'^allowManualPartitioning:[ \t]*true[ \t]*$', partition, re.M)
assert 'GRUB_DISABLE_OS_PROBER=false' in Path('/etc/default/grub.d/61-solaros-os-prober.cfg').read_text()
assert os.access('/usr/sbin/grub-install', os.X_OK) and os.access('/usr/sbin/update-grub', os.X_OK)
for name in ('systemd-timesyncd.service',):
    link = Path('/etc/systemd/system/sysinit.target.wants') / name
    assert link.is_symlink() and link.is_file() and os.readlink(link) != '/dev/null', str(link)
for name in ('pipewire.service','pipewire-pulse.service','wireplumber.service','solaros-session-audio.service'):
    link = Path('/etc/systemd/user/default.target.wants') / name
    assert link.is_symlink() and link.is_file() and os.readlink(link) != '/dev/null', str(link)
assert not (Path('/system-update').exists() or Path('/system-update').is_symlink())
print(json.dumps({'identity':release,'desktop_version':originos.__version__, 'clock_enabled':True,
                  'app_discovery':True,'preinst_matches_component':True,'manual_partitioning':True,
                  'grub_tools':True,'pipewire_enabled':True, 'update_plan_parser':True,
                  'debian_catalog_packages':len(catalog.packages), 'catalog_architecture':catalog.architecture,
                  'accounts_and_usb_modules':True, 'lightdm_pam_preserved':True,
                  'live_recovery_uninitialized':True},sort_keys=True))
'''


class Builder:
    def __init__(self, args):
        self.args, self.base = args, BASES[args.arch]
        self.work, self.ram = args.work.resolve(), args.scratch.resolve()
        self.area = self.ram / ("rebuild-023-fix1-" + args.arch)
        self.root = self.area / "root"
        self.output = self.ram / ("SolarOS-Plus-0.2.3-Pro+-" + args.arch + ".iso")
        self.component = self.work / "dist" / COMPONENT
        self.env = {**os.environ, "ORIGINOS_IMAGE_BUILD":"1", "DEBIAN_FRONTEND":"noninteractive",
                    "LC_ALL":"C", "PYTHONDONTWRITEBYTECODE":"1"}
        self.state_path = self.area / "state.json"

    def guest(self, arguments, capture=False):
        if self.args.arch == "amd64":
            prefix = ["chroot", self.root]
        else:
            prefix = [self.args.proot, "-0", "-q", self.args.qemu, "-r", self.root,
                      "-b", "/dev", "-b", "/proc", "-b", "/sys", "-b", "/etc/resolv.conf", "-w", "/"]
        return run([*prefix, *arguments], capture=capture, env=self.env)

    def save(self, phase, **values):
        self.state.update(phase=phase, **values)
        temporary = self.state_path.with_suffix(".json.new")
        temporary.write_text(json.dumps(self.state, indent=2) + "\n")
        temporary.replace(self.state_path)

    def prepare(self):
        if os.geteuid() != 0:
            raise RuntimeError("Run inside the image-builder container as root")
        if not self.ram.is_dir() or self.ram == Path("/") or self.work == self.ram:
            raise RuntimeError("Use a dedicated executable /image-build tmpfs and /work project bind")
        probe = self.ram / ".solaros-exec-probe"
        if probe.exists():
            raise RuntimeError("An executable-filesystem probe already exists")
        try:
            shutil.copyfile("/usr/bin/true", probe)
            probe.chmod(0o700)
            run([probe])
        finally:
            probe.unlink(missing_ok=True)
        if not regular(self.component):
            raise RuntimeError("The final 0.2.3 component package is missing")
        component_sha = sha(self.component)
        sidecar = self.component.with_name(self.component.name + ".sha256")
        if sidecar.read_text().strip() != component_sha + "  " + COMPONENT:
            raise RuntimeError("Component package companion SHA256 mismatch")
        for field, expected in (("Package","solaros-desktop"),("Version",PACKAGE_VERSION),("Architecture","all")):
            if run(["dpkg-deb","--field",self.component,field],capture=True).stdout.strip() != expected:
                raise RuntimeError("Unexpected component package " + field)
        if self.args.arch == "arm64" and not os.access(self.args.proot, os.X_OK):
            raise RuntimeError("ARM64 requires the reviewed modern PRoot; pass --proot PATH")
        self.base_path = self.args.base
        if self.base_path is None:
            preferred = self.ram / ("base-" + BASE_VERSION + "-" + self.args.arch + ".iso")
            self.base_path = preferred if preferred.exists() else self.work / "dist" / BASE_VERSION / self.base.name
            if not self.base_path.exists():
                self.base_path = reconstruct_base(self.base, baseline_parts(self.work, self.args.arch), preferred)
        self.base_path = self.base_path.resolve()
        verify_base(self.base_path, self.base)
        identity = {"arch":self.args.arch,"base_sha256":self.base.sha256,"component_sha256":component_sha}
        if self.area.exists():
            if not self.args.resume or not self.state_path.is_file():
                raise RuntimeError("Scratch build already exists; inspect it, then use --resume")
            self.state = json.loads(self.state_path.read_text())
            if any(self.state.get(key) != value for key,value in identity.items()):
                raise RuntimeError("Resumed build input identity differs from its recorded inputs")
        else:
            self.area.mkdir()
            self.state = identity
            self.save("created")
        if self.output.exists() or self.output.is_symlink():
            if (self.args.resume and self.state.get("phase")=="packed"
                    and regular(self.output) and sha(self.output)==self.state.get("sha256")):
                return False
            raise RuntimeError("Refusing to overwrite an existing output ISO")
        return True

    def extract(self):
        if self.state["phase"] != "created": return
        for name in ("base.squashfs", "grub.cfg"):
            (self.area/name).unlink(missing_ok=True)
        if self.root.exists(): shutil.rmtree(self.root)
        run(["xorriso","-osirrox","on","-indev",self.base_path,
             "-extract","/live/filesystem.squashfs",self.area/"base.squashfs",
             "-extract","/boot/grub/grub.cfg",self.area/"grub.cfg"])
        iso_live_paths((self.area/"grub.cfg").read_text())
        run(["unsquashfs","-no-progress","-processors",self.args.jobs,"-d",self.root,self.area/"base.squashfs"])
        (self.area/"base.squashfs").unlink()
        self.save("extracted")

    def upgrade(self):
        if self.state["phase"] != "extracted": return
        if self.args.arch == "amd64" and not (self.root/"dev/null").exists():
            (self.root/"dev").mkdir(exist_ok=True)
            (self.root/"dev/null").touch(); (self.root/"dev/null").chmod(0o666)
        if self.guest(["/usr/bin/dpkg","--print-architecture"],capture=True).stdout.strip()!=self.args.arch:
            raise RuntimeError("The extracted filesystem has the wrong CPU architecture")
        if self.guest(["/usr/sbin/plymouth-set-default-theme"],capture=True).stdout.strip()!="originos":
            raise RuntimeError("The selected Plymouth theme or PRoot access translation is incorrect")
        (self.root/"tmp").mkdir(exist_ok=True); (self.root/"tmp").chmod(0o1777)
        package = self.root/"tmp/solaros-023-fix1.deb"
        shutil.copyfile(self.component,package)
        policy = self.root/"usr/sbin/policy-rc.d"
        backup = policy.with_name(policy.name+".solaros-023-fix1-backup")
        if (policy.exists() or policy.is_symlink()) and not (policy.is_file() and policy.read_text()==GUARD):
            if backup.exists() or backup.is_symlink(): raise RuntimeError("Conflicting service guard backup")
            policy.rename(backup)
        policy.write_text(GUARD); policy.chmod(0o755)
        try:
            apt=["/usr/bin/apt-get",*APT_OPTIONS]
            self.guest([*apt,"-o","APT::Update::Error-Mode=any","update"])
            plan=self.guest([*apt,"--simulate","--no-remove","--no-install-recommends","install",
                             "/tmp/solaros-023-fix1.deb","systemd-timesyncd","python3-apt"],capture=True).stdout
            for line in plan.splitlines():
                if line.startswith(("Remv ","Purg ")): raise RuntimeError("APT attempted a package removal")
                match=re.match(r"^Inst \S+ \[([^\]]+)\] \((\S+) ",line)
                if match:
                    run(["dpkg","--compare-versions",match[2],"ge",match[1]])
            self.guest([*apt,"-y","--no-remove","--no-install-recommends","install",
                        "/tmp/solaros-023-fix1.deb","systemd-timesyncd","python3-apt"])
            audit=self.guest(["/usr/bin/dpkg","--audit"],capture=True).stdout.strip()
            if audit: raise RuntimeError("DPKG audit is not clean: "+audit)
            self.guest(["/usr/sbin/ldconfig"])
            self.guest(["/usr/lib/originos/solaros-system-defaults","/"])
            control=self.area/"component-control"
            if control.exists(): shutil.rmtree(control)
            run(["dpkg-deb","--control",self.component,control])
            checks=self.guest(["/usr/bin/env","PYTHONPATH=/usr/lib/originos","/usr/bin/python3","-c",
                               VERIFY,sha(control/"preinst"),self.args.arch],capture=True).stdout
            (self.area/"target-verification.txt").write_text(checks)
            version,kernel,initrd=latest_kernel(self.root,self.args.arch)
            self.guest(["/usr/sbin/update-initramfs","-u","-k",version])
            contents=self.guest(["/usr/bin/lsinitramfs","/boot/"+initrd.name],capture=True).stdout
            for marker in ("themes/originos/wordmark.png","themes/originos/originos.script",version):
                if marker not in contents: raise RuntimeError("Missing initramfs content: "+marker)
            if not re.search(r"^(?:usr/)?bin/sh$",contents,re.M):
                raise RuntimeError("The regenerated initramfs lacks its startup shell")
            (self.area/"initramfs-contents.txt").write_text(contents)
        finally:
            restore_service_guard(self.root)
            package.unlink(missing_ok=True)
        self.save("upgraded",kernel_version=version)

    def pack(self):
        if self.state["phase"] not in ("upgraded","squashed"): return
        restore_service_guard(self.root)
        kernel_iso,initrd_iso=iso_live_paths((self.area/"grub.cfg").read_text())
        version,kernel,initrd=latest_kernel(self.root,self.args.arch)
        squash=self.area/"filesystem.squashfs"
        if self.state["phase"]=="upgraded":
            for path in (self.root/"var/cache/apt/archives").glob("*.deb"): path.unlink()
            for name in ("var/log/apt/history.log","var/log/apt/term.log","var/log/dpkg.log"):
                path=self.root/name
                if path.is_file(): path.write_text("")
            (self.root/"var/lib/dbus/machine-id").unlink(missing_ok=True)
            (self.root/"etc/machine-id").write_text("")
            packages=self.guest(["/usr/bin/dpkg-query","-W","-f=${Package} ${Version}\n"],capture=True).stdout
            (self.area/"filesystem.packages").write_text(packages)
            total=sum(p.stat().st_size for p in self.root.rglob("*") if p.is_file() and not p.is_symlink())
            (self.area/"filesystem.size").write_text(str(total)+"\n")
            (self.area/"disk-info").write_text(getattr(self,"disk_label","SolarOS+ 0.2.3 Pro+")+" — Debian 13 — "+self.args.arch+"\n")
            squash.unlink(missing_ok=True)
            run(["mksquashfs",self.root,squash,"-noappend","-comp",getattr(self,"compression","xz"),*(["-Xcompression-level","13"] if getattr(self,"compression","xz")=="zstd" else []),"-b","1M",
                 "-processors",self.args.jobs,"-mem","512M","-no-progress","-wildcards","-e",
                 "dev/*","proc/*","sys/*","run/*","tmp/*","var/tmp/*"])
            self.save("squashed",squash_sha256=sha(squash))
        elif sha(squash)!=self.state["squash_sha256"]:
            raise RuntimeError("The resumed filesystem SquashFS checksum changed")
        before=run(["xorriso","-indev",self.base_path,"-report_el_torito","plain"],capture=True).stdout
        required={"BIOS","UEFI"} if self.args.arch=="amd64" else {"UEFI"}
        if not required <= boot_platforms(before): raise RuntimeError("Baseline boot platforms are incomplete")
        temporary=self.output.with_name("."+self.output.name+".building")
        temporary.unlink(missing_ok=True)
        run(["xorriso","-indev",self.base_path,"-outdev",temporary,"-boot_image","any","replay",
             "-volid","SOLAROS_PLUS_"+self.args.arch.upper(),"-overwrite","on",
             "-map",squash,"/live/filesystem.squashfs","-map",kernel,kernel_iso,"-map",initrd,initrd_iso,
             "-map",self.area/"filesystem.packages","/live/filesystem.packages",
             "-map",self.area/"filesystem.size","/live/filesystem.size",
             "-map",self.area/"grub.cfg","/boot/grub/grub.cfg","-map",self.area/"disk-info","/.disk/info",
             "-commit","-end"])
        after=run(["xorriso","-indev",temporary,"-report_el_torito","plain"],capture=True).stdout
        if boot_platforms(after)!=boot_platforms(before): raise RuntimeError("Rebuilt boot platform metadata differs")
        temporary.chmod(0o644)
        os.link(temporary,self.output); temporary.unlink()
        digest=sha(self.output)
        sidecar=self.output.with_name(self.output.name+".sha256")
        with sidecar.open("x") as stream: stream.write(digest+"  "+self.output.name+"\n")
        sidecar.chmod(0o644)
        (self.area/"boot-before.txt").write_text(before); (self.area/"boot-after.txt").write_text(after)
        self.save("packed",iso=str(self.output),bytes=self.output.stat().st_size,sha256=digest,
                  boot_platforms=sorted(boot_platforms(after)))
        (self.work/"build"/getattr(self,"report_name","REBUILD-0.2.3-fix1-"+self.args.arch+".json")).write_text(json.dumps(self.state,indent=2)+"\n")
        if not self.args.keep_root:
            shutil.rmtree(self.root)
            squash.unlink()
        print("BUILT",self.output,self.output.stat().st_size,digest,flush=True)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch",required=True,choices=("amd64",))
    parser.add_argument("--work",type=Path,default=Path("/work"))
    parser.add_argument("--scratch",type=Path,default=Path("/image-build"))
    parser.add_argument("--base",type=Path,help="Moved verified baseline ISO; exact pinned hash still required")
    parser.add_argument("--proot",type=Path,default=Path("/image-build/proot-src/src/proot"))
    parser.add_argument("--qemu",type=Path,default=Path("/usr/bin/qemu-aarch64"))
    parser.add_argument("--jobs",type=int,choices=range(1,5),default=2)
    parser.add_argument("--resume",action="store_true")
    parser.add_argument("--keep-root",action="store_true",help="Retain large staged root for diagnosis; otherwise free it after success")
    args=parser.parse_args(argv)
    builder=Builder(args)
    if builder.prepare():
        builder.extract(); builder.upgrade(); builder.pack()
    return 0


if __name__=="__main__":
    try:
        raise SystemExit(main())
    except (OSError,RuntimeError,ValueError,subprocess.SubprocessError) as error:
        print("Image rebuild stopped:",error,file=sys.stderr,flush=True)
        raise SystemExit(1)
