#!/usr/bin/python3
"""Prepare a disposable, normal-root login-test disk without host mounts.

Default is plan-only. --prepare requires real container root and a dedicated
0600 marker in an otherwise empty /image-build output directory. The provided
source root is read only; all changes are made to the private ext4 image.
This directly booted test does not test Calamares partitioning or GRUB/UEFI.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

MARKER = 'SOLAROS_DISPOSABLE_INSTALLED_QA_V1\n'


def private_path(value):
    path = Path(value)
    if not path.is_absolute() or path.is_symlink() or not path.resolve().is_relative_to('/image-build'):
        raise ValueError('Use a private absolute path inside /image-build.')
    if path.resolve() == Path('/image-build') or ',' in str(path) or any(ord(c) < 32 for c in str(path)):
        raise ValueError('Use a dedicated child of /image-build.')
    return path.resolve()


def quote(value):
    return '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'


def run(command):
    result = subprocess.run(list(map(str, command)), capture_output=True, text=True, check=False, timeout=300)
    if result.returncode:
        raise RuntimeError('Disposable disk tool failed: ' + Path(str(command[0])).name + ': ' + result.stderr[-800:])
    return result.stdout


def sha(path):
    value = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1048576), b''):
            value.update(block)
    return value.hexdigest()


def kernel_pair(root):
    found = []
    for kernel in (root / 'boot').glob('vmlinuz-*-amd64'):
        version = kernel.name.removeprefix('vmlinuz-')
        initrd = kernel.with_name('initrd.img-' + version)
        if kernel.is_file() and initrd.is_file() and (root / 'lib/modules' / version).is_dir():
            key = [(0, int(piece)) if piece.isdigit() else (1, piece)
                   for piece in re.split(r'([0-9]+)', version)]
            found.append((key, kernel, initrd))
    if not found:
        raise ValueError('Source has no matching AMD64 kernel, initrd and modules.')
    _, kernel, initrd = max(found)
    return kernel, initrd


def disable_autologin(text):
    values = {'autologin-user': '', 'autologin-guest': 'false',
              'autologin-user-timeout': '0', 'autologin-in-background': 'false'}
    def replace(match):
        return match[1] + match[2] + '=' + values[match[2]]
    return re.sub(r'^([ \t]*)(autologin-user|autologin-guest|autologin-user-timeout|autologin-in-background)[ \t]*=.*$',
                  replace, text, flags=re.M)


def plan(root, output):
    root, output = private_path(root), private_path(output)
    if output == root or output.is_relative_to(root) or root.is_relative_to(output):
        raise ValueError('Use separate source-root and QA-output directories.')
    release = (root / 'etc/os-release').read_text()
    if not re.search(r'^ID=["\']?solaros(?:["\']|$)', release, re.M):
        raise ValueError('The source is not a SolarOS root filesystem.')
    kernel, initrd = kernel_pair(root)
    image = output / 'installed-login-qa.ext4'
    command = ['qemu-system-x86_64', '-name', 'SolarOS-0.2.3-Pro+-installed-login-QA',
               '-machine', 'q35', '-cpu', 'max', '-accel', 'tcg,tb-size=64', '-smp', '2', '-m', '2048',
               '-kernel', str(output / kernel.name), '-initrd', str(output / initrd.name),
               '-append', 'root=/dev/vda rw console=tty0 console=ttyS0,115200n8 systemd.unit=graphical.target solaros.accounts.qa=1',
               '-drive', 'file=' + str(image) + ',if=virtio,format=raw',
               '-vga', 'virtio', '-device', 'virtio-rng-pci', '-device', 'qemu-xhci',
               '-device', 'usb-kbd', '-device', 'usb-tablet', '-nic', 'none', '-display', 'none', '-no-reboot',
               '-qmp', 'unix:' + str(output / 'qa.qmp') + ',server=on,wait=off',
               '-chardev', 'socket,id=serial0,path=' + str(output / 'qa.serial') + ',server=on,wait=off,logfile=' + str(output / 'serial.log'),
               '-serial', 'chardev:serial0', '-pidfile', str(output / 'qa.pid')]
    return {'mode': 'plan_only', 'source_root': str(root), 'image': str(image),
            'image_bytes': 4 * 1024**3, 'kernel': str(kernel), 'initrd': str(initrd),
            'qemu': command, 'scope': 'Normal installed filesystem login/PAM/Trash only. Direct kernel boot; no Calamares partitioning, GRUB, UEFI or physical hardware claim.'}


def prepare(root, output):
    result = plan(root, output)
    root, output = Path(result['source_root']), private_path(output)
    if os.getuid() != 0 or os.geteuid() != 0 or 'PKEXEC_UID' in os.environ or not Path('/.dockerenv').is_file():
        raise ValueError('Preparation requires real root in the disposable builder container.')
    marker = output / '.disposable-installed-qa'
    directory = output.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != 0
            or stat.S_IMODE(directory.st_mode) != 0o700):
        raise ValueError('The private QA output directory must be root-owned0700.')
    info = marker.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or stat.S_IMODE(info.st_mode) != 0o600
            or marker.read_text() != MARKER or set(output.iterdir()) != {marker}):
        raise ValueError('Use an empty private QA directory with its root-owned0600 marker.')
    for name in ('mkfs.ext4', 'debugfs'):
        if not shutil.which(name):
            raise ValueError('Missing disposable image tool: ' + name)
    image = Path(result['image'])
    with image.open('xb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.truncate(result['image_bytes'])
    # No journal is needed for this disposable fixture; avoid allocating a
    # 128MiB journal in RAM. Root ownership and Unix/setuid modes come from -d.
    run(['mkfs.ext4', '-q', '-F', '-O', '^has_journal', '-L', 'SOLAROS_QA', '-d', root, image])
    changes = {'/etc/fstab': '/dev/vda / ext4 defaults 0 1\n', '/etc/machine-id': '', '/var/lib/dbus/machine-id': ''}
    for relative in ('etc/lightdm/lightdm.conf',):
        path = root / relative
        source = path.read_text() if path.is_file() else ''
        changes['/' + relative] = disable_autologin(source) + '\n[Seat:*]\nautologin-user=\nautologin-guest=false\n'
    for directory in ('usr/share/lightdm/lightdm.conf.d', 'etc/lightdm/lightdm.conf.d'):
        for path in sorted((root / directory).glob('*.conf')):
            if path.is_file() and not path.is_symlink():
                changes['/' + path.relative_to(root).as_posix()] = disable_autologin(path.read_text())
    with tempfile.TemporaryDirectory(prefix='disk-files-', dir=output) as temporary:
        commands = []
        for index, (target, text) in enumerate(changes.items()):
            source = Path(temporary) / ('file-%03d' % index)
            source.write_text(text)
            commands.extend(['rm ' + quote(target), 'write ' + quote(source) + ' ' + quote(target),
                             'set_inode_field ' + quote(target) + ' mode 0100644'])
        batch = Path(temporary) / 'debugfs-commands'
        batch.write_text('\n'.join(commands) + '\n')
        run(['debugfs', '-w', '-f', batch, image])
        for target, expected in changes.items():
            actual = run(['debugfs', '-R', 'cat ' + quote(target), image])
            if actual != expected:
                raise RuntimeError('A private installed-disk configuration did not verify: ' + target)
    for name in ('kernel', 'initrd'):
        source = Path(result[name])
        shutil.copyfile(source, output / source.name)
        (output / source.name).chmod(0o600)
        result[name + '_sha256'] = sha(source)
    result['mode'] = 'prepared_not_booted'
    result['filesystem_sha256_before_boot'] = sha(image)
    result['source_root_modified'] = False
    result['accounts'] = 'No accounts/passwords are created here. Seed fixture account(s) in the disposable source root before preparation.'
    (output / 'installed-disk-preparation.json').write_text(json.dumps(result, indent=2) + '\n')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--prepare', action='store_true')
    args = parser.parse_args()
    print(json.dumps(prepare(args.root, args.output) if args.prepare else plan(args.root, args.output), indent=2))


if __name__ == '__main__': main()
