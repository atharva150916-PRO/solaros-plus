#!/usr/bin/env python3
"""Create the Pro+ source ZIP from an explicit, verified source allowlist.

Default --check inspects inputs only. --build requires its frozen fingerprint.
ISO data, runtime QA evidence, private files and installed-system operations are
excluded. Existing artifacts and their checksum companions are never replaced.
"""
import argparse
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
NAME = 'SolarOS-plus-0.2.3-Pro+-source.zip'
ADDITIONAL_FILES = (
    'build/build-fix1.py', 'build/package-proplus-source.py',
    'build/fetch-public-baseline.py', 'build/build-proplus-persist-parts.py', 'build/BASELINE-PUBLIC-PARTS.json',
    'build/rebuild-023-fix1-image.py', 'build/rebuild-proplus-final.py',
    'build/split-023-proplus-release.py', 'build/rename-release-downloads.py',
    'build/023-boot-qa/adopt-controller.py', 'build/023-boot-qa/make-walkthrough.py',
    'build/023-fix1-qa/seed-installed-fixture.py', 'build/023-fix1-qa/qa-control.py',
    'build/023-fix1-qa/make-installed-disk.py', 'build/023-fix1-qa/run-installed.py',
    'build/023-fix1-qa/run-live.py',
    'build/023-fix1-qa/README.md',
)


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def checked_inputs(root):
    root = Path(root).resolve()
    source = load('proplus_source_allowlist', root / 'build/package-update.py')
    source.SOURCE_FILES = tuple(dict.fromkeys((*source.SOURCE_FILES, *ADDITIONAL_FILES)))
    repair = load('proplus_component_verifier', root / 'build/build-fix1.py')
    builder = repair.load_builder(root)
    repair.check_baseline(root, builder)
    package = root / 'dist' / repair.DEB_NAME
    companion = package.with_name(package.name + '.sha256')
    if (not package.is_file() or package.is_symlink()
            or companion.read_text().strip() != repair.sha256(package) + '  ' + package.name):
        raise ValueError('The final Pro+ component and checksum are required.')
    repair.verify_package(package, root, builder.DEPENDENCIES)
    files = source.source_inputs(root)
    fingerprint = hashlib.sha256()
    fingerprint.update(('component\0' + repair.sha256(package) + '\n').encode())
    for relative, path in sorted(files.items()):
        value = 'link:' + os.readlink(path) if path.is_symlink() else source.digest(path)
        fingerprint.update((relative + '\0' + value + '\n').encode())
    return source, files, fingerprint.hexdigest()


def build(root, expected):
    root = Path(root).resolve()
    output = root / 'dist' / NAME
    checksum = output.with_name(NAME + '.sha256')
    for path in (output, checksum):
        if path.exists() or path.is_symlink():
            raise ValueError('Refusing to overwrite a Pro+ source artifact: ' + str(path))
    source, files, fingerprint = checked_inputs(root)
    if fingerprint != expected:
        raise ValueError('The reviewed source inputs changed; run --check again.')
    with tempfile.TemporaryDirectory(prefix='.proplus-source-', dir=output.parent) as directory:
        candidate = Path(directory) / NAME
        source.write_archive(candidate, 'source', files)
        with zipfile.ZipFile(candidate) as archive:
            if archive.testzip() or set(archive.namelist()) != {'source/' + name for name in files}:
                raise ValueError('The Pro+ source archive contents are invalid.')
            for name, path in files.items():
                expected_data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
                if archive.read('source/' + name) != expected_data:
                    raise ValueError('A source input changed during packaging: ' + name)
        if checked_inputs(root)[2] != fingerprint:
            raise ValueError('Source or component inputs changed during packaging; nothing was published.')
        os.link(candidate, output)
        try:
            os.link(candidate.with_name(NAME + '.sha256'), checksum)
        except BaseException:
            output.unlink()
            raise
    return {'artifact': str(output), 'size': output.stat().st_size, 'sha256': source.digest(output),
            'source_sha256': fingerprint, 'files': len(files), 'installed_on_host': False}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--check', action='store_true')
    mode.add_argument('--build', action='store_true')
    parser.add_argument('--source-sha256')
    parser.add_argument('--root', type=Path, default=ROOT)
    args = parser.parse_args(argv)
    try:
        if args.build:
            if not args.source_sha256:
                parser.error('--build requires the reviewed --source-sha256 from --check')
            result = build(args.root, args.source_sha256)
        else:
            _, files, fingerprint = checked_inputs(args.root)
            result = {'mode': 'checked_only', 'artifact': str(args.root / 'dist' / NAME),
                      'files': len(files), 'source_sha256': fingerprint, 'installed_on_host': False}
        print(json.dumps(result, indent=2))
        return 0
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, 'Pro+ source packaging stopped: ' + str(error) + '\n')


if __name__ == '__main__':
    raise SystemExit(main())
