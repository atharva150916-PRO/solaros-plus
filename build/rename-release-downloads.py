#!/usr/bin/python3
"""Retarget verified release downloads without changing ISO or part bytes.

Creates a new directory with renamed part hardlinks (or safe local symlinks),
updated manifest/checksums and a matching Windows 7/macOS/Linux joiner. Never
edits or overwrites the existing release. No full ISO is created.
"""
import argparse
import hashlib
import os
from pathlib import Path
import re
import runpy
import shutil
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
MAX_PART = 100 * 1024 * 1024
REQUIRED = {'Join-SolarOS.cmd', 'Join-SolarOS.ps1', 'join.sh', 'README.txt'}


def digest(path, aggregate=None):
    result = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            result.update(chunk)
            if aggregate is not None:
                aggregate.update(chunk)
    return result.hexdigest()


def renamed(value):
    return value.replace('-preview-', '-')


def manifest_records(source, version, arch):
    if not re.fullmatch(r'[0-9]+\.[0-9]+\.[0-9]+', version) or arch not in ('amd64', 'arm64'):
        raise ValueError('Expected a numeric release version and supported architecture')
    iso = f'SolarOS-Plus-{version}-preview-{arch}.iso'
    path = source / (Path(iso).stem + '.manifest.txt')
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 256 * 1024:
        raise ValueError('Missing or invalid original manifest')
    lines = path.read_text(encoding='ascii').splitlines()
    if len(lines) < 3 or len(lines) > 1001 or lines[0] != 'SOLAROS-ISO-PARTS 1':
        raise ValueError('Invalid original manifest header or count')
    records = []
    for index, line in enumerate(lines[1:]):
        fields = line.split()
        expected_name = iso if index == 0 else iso + f'.part{index:03d}'
        if (len(fields) != 4 or fields[:2] != [('ISO' if index == 0 else 'PART'), expected_name]
                or not re.fullmatch(r'[1-9][0-9]{0,15}', fields[2])
                or not re.fullmatch(r'[0-9a-f]{64}', fields[3])):
            raise ValueError('Invalid or out-of-order original manifest entry')
        records.append((fields[1], int(fields[2]), fields[3]))
    if sum(r[1] for r in records[1:]) != records[0][1] or any(r[1] > MAX_PART for r in records[1:]):
        raise ValueError('Original part sizes do not match ISO')
    return records


def retarget_joiner(source, old_iso, manifest):
    stem = Path(old_iso).stem
    bundle = source / (stem + '-joiner.zip')
    sidecar = bundle.with_name(bundle.name + '.sha256')
    expected = digest(bundle) + '  ' + bundle.name
    if sidecar.read_text(encoding='ascii').strip() != expected:
        raise ValueError('Original joiner checksum mismatch')
    files = {}
    with zipfile.ZipFile(bundle) as archive:
        if archive.testzip() is not None or set(archive.namelist()) != REQUIRED | {stem + '.manifest.txt'}:
            raise ValueError('Unexpected original joiner contents')
        for name in sorted(REQUIRED):
            text = archive.read(name).decode('ascii').replace('\r\n', '\n')
            text = text.replace(stem, renamed(stem))
            text = re.sub(r'\bPreview\s+', '', text)
            if 'preview' in text.lower():
                raise ValueError('An old release label remains in joiner ' + name)
            files[name] = text
    script = files['Join-SolarOS.ps1']
    if '$algorithm.Clear()' not in script or '.Dispose(' in script or 'IsNullOrWhiteSpace' in script:
        raise ValueError('Windows 7 compatibility changed')
    for name in ('Join-SolarOS.cmd', 'Join-SolarOS.ps1', 'join.sh'):
        if renamed(stem) + '.manifest.txt' not in files[name]:
            raise ValueError('Joiner does not reference renamed manifest')
    files[renamed(stem) + '.manifest.txt'] = manifest
    return files


def rename_release(source, output, version, arch):
    source, output = Path(source).resolve(), Path(output).absolute()
    if output.exists() or output.is_symlink():
        raise FileExistsError('Refusing to overwrite existing renamed downloads')
    records = manifest_records(source, version, arch)
    iso, iso_size, iso_hash = records[0]
    aggregate = hashlib.sha256()
    for name, length, expected in records[1:]:
        path = source / name
        if not path.is_file() or path.is_symlink() or path.stat().st_size != length or digest(path, aggregate) != expected:
            raise ValueError('Original part integrity failed: ' + name)
    if aggregate.hexdigest() != iso_hash:
        raise ValueError('Full ISO reconstruction checksum failed')
    manifest = 'SOLAROS-ISO-PARTS 1\n'
    manifest += ''.join(f'{"ISO" if i == 0 else "PART"} {renamed(n)} {s} {h}\n'
                        for i, (n, s, h) in enumerate(records))
    files = retarget_joiner(source, iso, manifest)
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix='.renamed-downloads-', dir=output.parent))
    try:
        link_modes = []
        for name, _, _ in records[1:]:
            original, destination = source / name, staging / renamed(name)
            try:
                os.link(original, destination)
                link_modes.append('hardlink')
            except OSError:
                destination.symlink_to(original)
                link_modes.append('symlink')
        (staging / (renamed(Path(iso).stem) + '.manifest.txt')).write_text(manifest, encoding='ascii')
        (staging / (renamed(iso) + '.sha256')).write_text(iso_hash + '  ' + renamed(iso) + '\n', encoding='ascii')
        bundle_name = renamed(Path(iso).stem) + '-joiner.zip'
        with zipfile.ZipFile(staging / bundle_name, 'x', compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
            for name, text in sorted(files.items()):
                if name.endswith(('.cmd', '.ps1', '.txt')):
                    text = text.replace('\n', '\r\n')
                entry = zipfile.ZipInfo(name)
                entry.create_system = 3
                entry.external_attr = (0o100755 if name.endswith(('.cmd', '.sh')) else 0o100644) << 16
                entry.compress_type = zipfile.ZIP_DEFLATED
                archive.writestr(entry, text.encode('ascii'))
        with zipfile.ZipFile(staging / bundle_name) as archive:
            if archive.testzip() is not None or set(archive.namelist()) != set(files):
                raise RuntimeError('New joiner archive verification failed')
            for name, text in files.items():
                if archive.read(name).decode('ascii').replace('\r\n', '\n') != text:
                    raise RuntimeError('New joiner contents verification failed')
        bundle_hash = digest(staging / bundle_name)
        (staging / (bundle_name + '.sha256')).write_text(bundle_hash + '  ' + bundle_name + '\n', encoding='ascii')
        for path in staging.iterdir():
            if not path.is_symlink() and path.name not in {renamed(r[0]) for r in records[1:]}:
                path.chmod(0o644)
        staging.chmod(0o755)
        publisher = runpy.run_path(str(ROOT / 'build/split-023-release.py'))['publish_directory']
        publisher(staging, output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {'architecture': arch, 'version': version, 'directory': str(output),
            'iso_name': renamed(iso), 'iso_bytes': iso_size, 'iso_sha256': iso_hash,
            'parts': len(records) - 1, 'part_link_modes': sorted(set(link_modes)),
            'small_files': [{'name': p.name, 'bytes': p.stat().st_size, 'sha256': digest(p)}
                            for p in sorted(output.iterdir()) if '.part' not in p.name]}


def main():
    import json
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--version', required=True)
    parser.add_argument('--arch', choices=('amd64', 'arm64'), required=True)
    args = parser.parse_args()
    print(json.dumps(rename_release(args.source, args.output, args.version, args.arch), indent=2))


if __name__ == '__main__':
    main()
