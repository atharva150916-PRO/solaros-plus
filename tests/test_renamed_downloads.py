"""Renamed downloads retain byte identity and assemble using their new names."""
import contextlib
import hashlib
import importlib.util
import io
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    value = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(value)
    return value


rename = module('rename_downloads', ROOT / 'build/rename-release-downloads.py')
split = module('split_for_rename', ROOT / 'build/split-023-release.py')


class RenamedDownloadsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='SolarOS renamed files with spaces ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.contents = b'boot fixture\0' + bytes(range(128))
        self.sha = hashlib.sha256(self.contents).hexdigest()

    def source(self, arch='amd64', version='0.2.3'):
        with patch.object(split, 'VERSION', version):
            iso = self.root / split.iso_name(arch)
            iso.write_bytes(self.contents)
            iso.with_name(iso.name + '.sha256').write_text(self.sha + '  ' + iso.name + '\n')
            source = self.root / (version + '-' + arch + '-source')
            with contextlib.redirect_stdout(io.StringIO()):
                split.split_release(arch, iso, source, part_size=29)
        return source

    def test_both_actual_version_joiners_create_renamed_iso_without_changing_originals(self):
        for arch, version in (('amd64', '0.2.3'), ('arm64', '0.2.2')):
            with self.subTest(arch=arch):
                source = self.source(arch, version)
                originals = {p.name: (rename.digest(p), p.stat().st_mode) for p in source.iterdir()}
                output = self.root / ('renamed ' + arch)
                result = rename.rename_release(source, output, version, arch)
                self.assertEqual(result['iso_sha256'], self.sha)
                self.assertEqual(result['iso_name'], f'SolarOS-Plus-{version}-{arch}.iso')
                self.assertFalse((output / result['iso_name']).exists())
                self.assertTrue(all('preview' not in p.name.lower() for p in output.iterdir()))
                bundle = output / (Path(result['iso_name']).stem + '-joiner.zip')
                extracted = self.root / ('joiner ' + arch)
                with zipfile.ZipFile(bundle) as archive:
                    self.assertIsNone(archive.testzip())
                    for name in archive.namelist():
                        self.assertNotIn('preview', name.lower())
                        self.assertNotIn(b'preview', archive.read(name).lower())
                    powershell = archive.read('Join-SolarOS.ps1')
                    self.assertIn(b'$algorithm.Clear()', powershell)
                    self.assertNotIn(b'.Dispose(', powershell)
                    self.assertNotIn(b'IsNullOrWhiteSpace', powershell)
                    archive.extractall(extracted)
                process = subprocess.run(['/bin/sh', str(extracted / 'join.sh'), str(output)],
                                         text=True, capture_output=True, timeout=10)
                self.assertEqual(process.returncode, 0, process.stderr)
                self.assertEqual((output / result['iso_name']).read_bytes(), self.contents)
                again = subprocess.run(['/bin/sh', str(extracted / 'join.sh'), str(output)],
                                       text=True, capture_output=True, timeout=10)
                self.assertNotEqual(again.returncode, 0)
                self.assertIn('already exists', again.stderr)
                self.assertEqual({p.name: (rename.digest(p), p.stat().st_mode) for p in source.iterdir()}, originals)

    def test_corrupt_original_part_refuses_new_output(self):
        source = self.source()
        part = next(source.glob('*.part001'))
        part.write_bytes(b'corrupted')
        output = self.root / 'bad result'
        with self.assertRaisesRegex(ValueError, 'integrity'):
            rename.rename_release(source, output, '0.2.3', 'amd64')
        self.assertFalse(output.exists())

    def test_existing_output_is_never_replaced(self):
        source = self.source()
        output = self.root / 'keep'; output.mkdir()
        marker = output / 'keep.txt'; marker.write_text('keep')
        with self.assertRaises(FileExistsError):
            rename.rename_release(source, output, '0.2.3', 'amd64')
        self.assertEqual(marker.read_text(), 'keep')

    def test_missing_original_part_refuses_new_output(self):
        source = self.source()
        next(source.glob('*.part002')).unlink()
        output = self.root / 'missing result'
        with self.assertRaisesRegex(ValueError, 'integrity'):
            rename.rename_release(source, output, '0.2.3', 'amd64')
        self.assertFalse(output.exists())

    def test_new_joiner_missing_part_refuses_partial_iso_and_reports_checked_folder(self):
        source = self.source()
        output = self.root / 'renamed'
        result = rename.rename_release(source, output, '0.2.3', 'amd64')
        (output / (result['iso_name'] + '.part001')).unlink()
        bundle = output / (Path(result['iso_name']).stem + '-joiner.zip')
        extracted = self.root / 'extracted'
        with zipfile.ZipFile(bundle) as archive:
            archive.extractall(extracted)
        process = subprocess.run(['/bin/sh', str(extracted / 'join.sh'), str(output)],
                                 text=True, capture_output=True, timeout=10)
        self.assertNotEqual(process.returncode, 0)
        self.assertIn(str(output), process.stderr)
        self.assertIn('complete part set was not found', process.stderr)
        self.assertFalse((output / result['iso_name']).exists())


if __name__ == '__main__':
    unittest.main()
