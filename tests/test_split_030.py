"""Tiny release fixtures exercise packaging and shipped joiner filenames."""
import contextlib
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("split_030", ROOT / "build/split-023-proplus-release.py")
splitter = importlib.util.module_from_spec(spec)
spec.loader.exec_module(splitter)
splitter.VERSION="0.3.0"


class Split030Tests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="SolarOS 030 release with spaces ")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.contents = b"tiny boot ISO fixture\0" + bytes(range(60))
        self.expected = hashlib.sha256(self.contents).hexdigest()

    def fixture(self, arch):
        iso = self.root / splitter.iso_name(arch)
        iso.write_bytes(self.contents)
        sidecar = iso.with_name(iso.name + ".sha256")
        sidecar.write_text(self.expected + "  " + iso.name + "\n")
        return iso, self.root / "0.3.0" / (arch + "-parts")

    def split(self, arch, iso, output, **kwargs):
        with contextlib.redirect_stdout(io.StringIO()):
            return splitter.split_release(arch, iso, output, part_size=17, **kwargs)

    def test_both_architectures_have_correct_joiner_manifest_names_and_exact_reconstruction(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(arch=arch):
                iso, output = self.fixture(arch)
                result = self.split(arch, iso, output)
                part_paths = [output / name for name, _, _ in result["parts"]]
                self.assertEqual(b"".join(path.read_bytes() for path in part_paths), self.contents)
                self.assertTrue(all(path.stat().st_size <= 17 for path in part_paths))
                self.assertEqual(result["sha256"], self.expected)
                manifest_name = iso.stem + ".manifest.txt"
                lines = result["manifest"].read_text().splitlines()
                self.assertEqual(lines[0], "SOLAROS-ISO-PARTS 1")
                self.assertEqual(lines[1], "ISO %s %d %s" % (iso.name, len(self.contents), self.expected))
                self.assertEqual(lines[2:], ["PART %s %d %s" % part for part in result["parts"]])
                self.assertEqual((output / (iso.name + ".sha256")).read_text(), iso.with_name(iso.name + ".sha256").read_text())
                self.assertEqual((output / (result["bundle"].name + ".sha256")).read_text().split()[0], splitter.digest(result["bundle"]))
                extracted = output / "joiner extracted folder"
                extracted.mkdir()
                with zipfile.ZipFile(result["bundle"]) as archive:
                    self.assertIsNone(archive.testzip())
                    self.assertEqual(set(archive.namelist()), set(splitter.REQUIRED) | {manifest_name})
                    for name in ("Join-SolarOS.cmd", "Join-SolarOS.ps1", "join.sh", "README.txt"):
                        data = archive.read(name)
                        self.assertNotIn(b"0.2.0", data)
                        self.assertNotIn(b"0.2.1", data)
                    for name in ("Join-SolarOS.cmd", "Join-SolarOS.ps1", "join.sh"):
                        self.assertIn(manifest_name.encode(), archive.read(name))
                    powershell = archive.read("Join-SolarOS.ps1")
                    self.assertIn(('$ExpectedIso = "' + iso.name + '"').encode(), powershell)
                    self.assertIn(b"$algorithm.Clear()", powershell)
                    self.assertNotIn(b".Dispose(", powershell)
                    for name in ("Join-SolarOS.cmd", "Join-SolarOS.ps1", "README.txt", manifest_name):
                        self.assertIn(b"\r\n", archive.read(name))
                    readme = archive.read("README.txt")
                    self.assertIn(("ALL %d numbered" % len(part_paths)).encode(), readme)
                    self.assertIn(iso.name.encode(), readme)
                    self.assertIn(b"Windows 7 or Windows 10", readme)
                    self.assertIn(b"macOS or Linux", readme)
                    archive.extractall(extracted)
                joined = subprocess.run(["/bin/sh", str(extracted / "join.sh")],
                                        capture_output=True, text=True, timeout=10,
                                        env={**os.environ, "HOME": str(self.root)})
                self.assertEqual(joined.returncode, 0, joined.stderr)
                self.assertEqual((output / iso.name).read_bytes(), self.contents)
                self.assertEqual(splitter.digest(output / iso.name), self.expected)
                self.assertEqual(iso.read_bytes(), self.contents)
                again = subprocess.run(["/bin/sh", str(extracted / "join.sh")],
                                       capture_output=True, text=True, timeout=10)
                self.assertNotEqual(again.returncode, 0)
                self.assertIn("already exists", again.stderr)
                self.assertEqual((output / iso.name).read_bytes(), self.contents)

    def test_bad_iso_hash_and_malformed_sidecar_create_no_output(self):
        iso, output = self.fixture("amd64")
        sidecar = iso.with_name(iso.name + ".sha256")
        for text in ("0" * 64 + "  " + iso.name + "\n", self.expected + "  wrong.iso\n", "not a hash\n",
                     self.expected + "  " + iso.name + "\n" + self.expected + "  " + iso.name + "\n"):
            with self.subTest(text=text):
                sidecar.write_text(text)
                with self.assertRaises((RuntimeError, ValueError)):
                    self.split("amd64", iso, output)
                self.assertFalse(output.exists())
                self.assertFalse(output.parent.exists())

    def test_existing_output_including_empty_directory_is_never_reused(self):
        iso, output = self.fixture("amd64")
        output.mkdir(parents=True)
        with self.assertRaises(FileExistsError):
            self.split("amd64", iso, output)
        marker = output / "keep"
        marker.write_text("original")
        with self.assertRaises(FileExistsError):
            self.split("amd64", iso, output)
        self.assertEqual(list(output.iterdir()), [marker])
        self.assertEqual(marker.read_text(), "original")

    def test_racing_output_is_preserved_and_staging_is_removed(self):
        iso, output = self.fixture("arm64")
        publish = splitter.publish_directory

        def racing_publish(staging, destination):
            destination.mkdir()
            # The destination is intentionally empty: os.rename alone would
            # replace it on Linux, so this checks the actual exclusive syscall.
            publish(staging, destination)

        with patch.object(splitter, "publish_directory", side_effect=racing_publish):
            with self.assertRaises(FileExistsError):
                self.split("arm64", iso, output)
        self.assertTrue(output.is_dir())
        self.assertEqual(list(output.iterdir()), [])
        self.assertEqual(list(output.parent.iterdir()), [output])

    def test_source_changed_after_initial_hash_does_not_publish_partial_release(self):
        original_digest = splitter.digest
        for change in (lambda data: data[:-1], lambda data: data + b"extra", lambda data: b"X" + data[1:]):
            with self.subTest(change=change):
                iso, output = self.fixture("amd64")

                def change_after_verification(path):
                    value = original_digest(path)
                    if path == iso:
                        iso.write_bytes(change(self.contents))
                    return value

                with patch.object(splitter, "digest", side_effect=change_after_verification):
                    with self.assertRaisesRegex(RuntimeError, "changed|truncated"):
                        self.split("amd64", iso, output)
                self.assertFalse(output.exists())
                self.assertEqual(list(output.parent.iterdir()), [])

    def test_architecture_release_name_and_part_cap_are_enforced(self):
        iso, output = self.fixture("amd64")
        with self.assertRaisesRegex(ValueError, "Expected ISO"):
            self.split("arm64", iso, output)
        for part_size in (0, -1, True, splitter.PART_SIZE + 1):
            with self.subTest(part_size=part_size), self.assertRaisesRegex(ValueError, "100 MiB"):
                splitter.split_release("amd64", iso, output, part_size=part_size)
        self.assertEqual(splitter.PART_SIZE, 104857600)
        self.assertFalse(output.exists())

    def test_uncorrected_windows_template_is_rejected_before_output(self):
        iso, output = self.fixture("amd64")
        read_text = Path.read_text

        def uncorrected(path, *args, **kwargs):
            text = read_text(path, *args, **kwargs)
            if path.name == "Join-SolarOS.ps1":
                return text.replace("$algorithm.Clear()", "$algorithm.Dispose()")
            return text

        with patch.object(Path, "read_text", uncorrected):
            with self.assertRaisesRegex(ValueError, "cleanup compatibility"):
                self.split("amd64", iso, output)
        self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
