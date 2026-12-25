#!/usr/bin/env python3
"""Assemble the installed-system repair patch without installing anything.

The default --check reports an input fingerprint. --build requires that exact
fingerprint and publishes new artifacts only after their contents are checked.
The original 0.2.3 builder and released artifacts are never modified.
"""
import argparse
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import tarfile
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = '0.2.3+pro1'
PRODUCT_NAME = 'SolarOS+0.2.3Pro+'
BASE_NAME = 'solaros-desktop_0.2.3_all.deb'
BASE_SHA256 = 'f27d12e81694c98a071b9545fee81e953d4b3333e9cc258d38ffedb9df11ca63'
DEB_NAME = 'solaros-desktop_' + VERSION + '_all.deb'
ZIP_NAME = 'SolarOS-plus-0.2.3-Pro+-desktop-update.zip'
README = 'docs/SolarOS-0.2.3-Pro+-README.txt'
REQUIRED = (
    'usr/lib/originos/originos/trash.py',
    'usr/lib/originos/originos/login_integration.py',
    'usr/lib/originos/originos/greeter.py',
    'usr/lib/originos/originos/accounts_ui.py',
    'usr/lib/originos/originos/desktop.py',
    'usr/lib/originos/originos/profile_backend.py',
    'usr/lib/originos/originos/usb_backend.py',
    'usr/lib/originos/originos/usb_manager.py',
    'usr/lib/solaros-plus/solaros-profile-helper',
    'usr/share/polkit-1/actions/org.solaros.profile.policy',
)


def sha256(path):
    result = hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda: source.read(1024 * 1024), b''):
            result.update(block)
    return result.hexdigest()


def load_builder(root):
    path = Path(root) / 'build/build-component.py'
    spec = importlib.util.spec_from_file_location('solaros_fix1_component', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if module.VERSION != '0.2.3':
        raise ValueError('The repair must use the unchanged 0.2.3 component builder.')
    return module


def metadata(path, field):
    return subprocess.check_output(['/usr/bin/dpkg-deb', '--field', str(path), field], text=True).strip()


def check_baseline(root, builder):
    baseline = root / 'dist' / BASE_NAME
    if not baseline.is_file() or baseline.is_symlink() or sha256(baseline) != BASE_SHA256:
        raise ValueError('The immutable released 0.2.3 package is missing or changed.')
    if baseline.with_name(BASE_NAME + '.sha256').read_text().strip() != BASE_SHA256 + '  ' + BASE_NAME:
        raise ValueError('The original 0.2.3 checksum companion changed.')
    for field, expected in (('Package', 'solaros-desktop'), ('Version', '0.2.3'),
                            ('Architecture', 'all'), ('Depends', builder.DEPENDENCIES)):
        if metadata(baseline, field) != expected:
            raise ValueError('Unexpected original component metadata: ' + field)


def input_fingerprint(root):
    root = Path(root)
    for relative in REQUIRED:
        path = root / 'rootfs' / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError('A required repair input is missing: ' + relative)
    files = [root / README, root / 'build/build-component.py', root / 'build/build-fix1.py']
    for tree in ('rootfs', 'packaging'):
        for current, directories, filenames in os.walk(root / tree, followlinks=False):
            directories[:] = sorted(name for name in directories if name != '__pycache__')
            for name in sorted(filenames):
                if not name.endswith(('.pyc', '.pyo')):
                    files.append(Path(current) / name)
            for name in directories[:]:
                path = Path(current) / name
                if path.is_symlink():
                    files.append(path)
                    directories.remove(name)
    fingerprint = hashlib.sha256()
    for path in sorted(set(files)):
        relative = path.relative_to(root).as_posix()
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            value = 'link:' + os.readlink(path)
        elif stat.S_ISREG(info.st_mode):
            value = sha256(path)
            if path.suffix == '.py':
                compile(path.read_bytes(), str(path), 'exec')
        else:
            raise ValueError('Unexpected repair source type: ' + relative)
        fingerprint.update((relative + '\0' + value + '\n').encode())
    return fingerprint.hexdigest()


def verify_package(path, root, dependencies):
    for field, expected in (('Package', 'solaros-desktop'), ('Version', VERSION),
                            ('Architecture', 'all'), ('Depends', dependencies)):
        if metadata(path, field) != expected:
            raise ValueError('Unexpected repair package metadata: ' + field)
    data = subprocess.check_output(['/usr/bin/dpkg-deb', '--fsys-tarfile', str(path)])
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = {member.name.removeprefix('./').rstrip('/'): member for member in archive.getmembers()}
        if any(member.uid != 0 or member.gid != 0 for member in members.values()):
            raise ValueError('The package contains a non-root-owned payload.')
        for relative in REQUIRED:
            member = members.get(relative)
            if not member or not member.isfile():
                raise ValueError('Missing packaged repair input: ' + relative)
            if archive.extractfile(member).read() != (root / 'rootfs' / relative).read_bytes():
                raise ValueError('Packaged repair input changed: ' + relative)
        helper = members['usr/lib/solaros-plus/solaros-profile-helper']
        if helper.mode != 0o755:
            raise ValueError('The profile helper must be executable in the package.')


def outputs(root):
    dist = Path(root) / 'dist'
    return [dist / name for name in (DEB_NAME, DEB_NAME + '.sha256', ZIP_NAME, ZIP_NAME + '.sha256')]


def refuse_outputs(root):
    for path in outputs(root):
        if path.exists() or path.is_symlink():
            raise ValueError('Refusing to overwrite a repair artifact: ' + str(path))


def build(root, expected_source_sha256):
    root = Path(root).resolve()
    refuse_outputs(root)
    builder = load_builder(root)
    check_baseline(root, builder)
    fingerprint = input_fingerprint(root)
    if expected_source_sha256 != fingerprint:
        raise ValueError('Repair inputs changed; run --check and freeze the reviewed sources first.')
    published = []
    with tempfile.TemporaryDirectory(prefix='.solaros-fix1-', dir=root / 'dist') as directory:
        work = Path(directory)
        project = work / 'project'
        (project / 'dist').mkdir(parents=True)
        (project / 'rootfs').symlink_to(root / 'rootfs', target_is_directory=True)
        (project / 'packaging').symlink_to(root / 'packaging', target_is_directory=True)
        builder.VERSION = VERSION
        package = builder.build(project)
        verify_package(package, root, builder.DEPENDENCIES)
        if input_fingerprint(root) != fingerprint:
            raise ValueError('Repair inputs changed during packaging; no artifact was published.')
        package_checksum = package.with_name(package.name + '.sha256')
        archive = work / ZIP_NAME
        contents = {DEB_NAME: package.read_bytes(), DEB_NAME + '.sha256': package_checksum.read_bytes(),
                    'README.txt': (root / README).read_bytes()}
        with zipfile.ZipFile(archive, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zipped:
            for name, payload in sorted(contents.items()):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.create_system = 3
                info.external_attr = 0o100644 << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                zipped.writestr(info, payload, compresslevel=9)
        with zipfile.ZipFile(archive) as zipped:
            if zipped.testzip() or set(zipped.namelist()) != set(contents):
                raise ValueError('Repair ZIP verification failed.')
            if any(zipped.read(name) != data for name, data in contents.items()):
                raise ValueError('Repair ZIP contents changed.')
        companion = archive.with_name(archive.name + '.sha256')
        companion.write_text(sha256(archive) + '  ' + ZIP_NAME + '\n')
        candidates = [package, package_checksum, archive, companion]
        # Link only fully checked files; never replace existing paths, even if
        # another process creates them after the initial existence check.
        try:
            for source, target in zip(candidates, outputs(root)):
                os.link(source, target)
                published.append(target)
        except BaseException:
            for path in published:
                path.unlink()
            raise
    check_baseline(root, load_builder(root))
    return {'product': PRODUCT_NAME, 'version': VERSION, 'source_sha256': fingerprint,
            'artifacts': [{'path': str(path), 'size': path.stat().st_size, 'sha256': sha256(path)}
                          for path in outputs(root)], 'installed_on_host': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true', help='default: validate inputs and report their fingerprint')
    mode.add_argument('--build', action='store_true', help='assemble the reviewed patch; never install it')
    parser.add_argument('--source-sha256', help='required frozen input fingerprint for --build')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    root = args.root.resolve()
    try:
        if args.build:
            if not args.source_sha256:
                parser.error('--build requires the reviewed --source-sha256 from --check')
            result = build(root, args.source_sha256)
        else:
            check_baseline(root, load_builder(root))
            refuse_outputs(root)
            result = {'mode': 'checked_only', 'product': PRODUCT_NAME, 'version': VERSION,
                      'source_sha256': input_fingerprint(root),
                      'outputs': [str(path) for path in outputs(root)], 'installed_on_host': False}
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, 'Repair packaging stopped: ' + str(error) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
