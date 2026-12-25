"""Run the Unix ISO joiner only on tiny generated fixture parts."""
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
NAME = "SolarOS-Plus-0.2.0-preview-amd64.iso"
MANIFEST = "SolarOS-Plus-0.2.0-preview-amd64.manifest.txt"


def digest(data):
    return hashlib.sha256(data).hexdigest()


class JoinerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solaros joiner spaces ")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.joiner = self.root / "joiner folder"
        self.joiner.mkdir()
        self.home = self.root / "user home"
        self.home.mkdir()
        self.downloads = self.home / "Downloads"
        self.downloads.mkdir()
        self.script = self.joiner / "join.sh"
        shutil.copyfile(ROOT / "scripts/joiner/join.sh", self.script)
        self.contents = [b"tiny ISO header\0", b"middle part with data\n", b"last bytes\xff"]
        self.iso = b"".join(self.contents)
        self.names = [NAME + ".part%03d" % (index + 1) for index in range(len(self.contents))]
        self.write_manifest()

    def write_manifest(self, iso_hash=None):
        lines = ["SOLAROS-ISO-PARTS 1", "ISO %s %s %s" % (NAME, len(self.iso), iso_hash or digest(self.iso))]
        for name, data in zip(self.names, self.contents):
            lines.append("PART %s %s %s" % (name, len(data), digest(data)))
        self.manifest = self.joiner / MANIFEST
        self.manifest.write_text("\n".join(lines) + "\n", encoding="ascii")

    def parts(self, folder):
        for name, data in zip(self.names, self.contents):
            (folder / name).write_bytes(data)

    def run_joiner(self, success=True):
        result = subprocess.run(["/bin/sh", str(self.script)], cwd=self.root, env={**os.environ, "HOME": str(self.home)}, capture_output=True, text=True, timeout=10)
        if success:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse(list(self.root.rglob(".solaros-join.*")), "Partial output was not removed")
        return result

    def test_parts_beside_joiner_with_spaces_produce_exact_iso(self):
        self.parts(self.joiner)
        result = self.run_joiner()
        self.assertEqual((self.joiner / NAME).read_bytes(), self.iso)
        self.assertIn(digest(self.iso), result.stdout)
        self.assertTrue(all((self.joiner / name).exists() for name in self.names))

    def test_complete_part_set_can_be_in_parent_folder(self):
        self.parts(self.root)
        self.run_joiner()
        self.assertEqual((self.root / NAME).read_bytes(), self.iso)

    def test_complete_downloads_set_used_instead_of_partial_local_set(self):
        (self.joiner / self.names[0]).write_bytes(self.contents[0])
        self.parts(self.downloads)
        self.run_joiner()
        self.assertEqual((self.downloads / NAME).read_bytes(), self.iso)
        self.assertFalse((self.joiner / NAME).exists())

    def test_incomplete_parts_are_not_mixed_between_folders(self):
        (self.joiner / self.names[0]).write_bytes(self.contents[0])
        for name, data in zip(self.names[1:], self.contents[1:]):
            (self.root / name).write_bytes(data)
        result = self.run_joiner(False)
        self.assertIn("complete part set", result.stderr)
        for folder in (self.joiner, self.root, self.downloads):
            self.assertIn(str(folder), result.stderr)
            self.assertFalse((folder / NAME).exists())

    def test_bad_part_checksum_fails_before_output_is_created(self):
        self.parts(self.joiner)
        damaged = b"X" + self.contents[1][1:]
        (self.joiner / self.names[1]).write_bytes(damaged)
        result = self.run_joiner(False)
        self.assertIn("Checksum mismatch", result.stderr)
        self.assertIn(self.names[1], result.stderr)
        self.assertFalse((self.joiner / NAME).exists())

    def test_wrong_part_size_fails_before_output_is_created(self):
        self.parts(self.joiner)
        (self.joiner / self.names[1]).write_bytes(b"truncated")
        result = self.run_joiner(False)
        self.assertIn("Incorrect part size", result.stderr)
        self.assertFalse((self.joiner / NAME).exists())

    def test_existing_iso_is_never_overwritten(self):
        self.parts(self.joiner)
        output = self.joiner / NAME
        output.write_bytes(b"keep existing ISO")
        result = self.run_joiner(False)
        self.assertIn("already exists", result.stderr)
        self.assertEqual(output.read_bytes(), b"keep existing ISO")

    def test_dangling_iso_symlink_is_never_replaced(self):
        self.parts(self.joiner)
        output = self.joiner / NAME
        output.symlink_to(self.root / "not-yet-existing")
        self.run_joiner(False)
        self.assertTrue(output.is_symlink())
        self.assertFalse((self.root / "not-yet-existing").exists())

    def test_final_sha_failure_removes_temporary_output_and_keeps_parts(self):
        self.parts(self.joiner)
        self.write_manifest("0" * 64)
        result = self.run_joiner(False)
        self.assertIn("Joined ISO SHA-256", result.stderr)
        self.assertFalse((self.joiner / NAME).exists())
        self.assertTrue(all((self.joiner / name).exists() for name in self.names))

    def test_manifest_rejects_paths_duplicates_gaps_empty_sets_and_size_mismatch(self):
        self.parts(self.joiner)
        valid = self.manifest.read_text()
        cases = [valid.replace(self.names[0], "../escape"), valid.replace(self.names[1], self.names[0]), valid.replace(".part002", ".part009"), "\n".join(valid.splitlines()[:2]) + "\n", valid.replace("ISO %s %s" % (NAME, len(self.iso)), "ISO %s 99999" % NAME), valid.replace(digest(self.contents[0]), "z" * 64)]
        for content in cases:
            with self.subTest(content=content):
                self.manifest.write_text(content)
                result = self.run_joiner(False)
                self.assertIn("Malformed manifest", result.stderr)
                self.assertFalse((self.joiner / NAME).exists())

    def test_crlf_manifest_is_supported(self):
        self.parts(self.joiner)
        self.manifest.write_bytes(self.manifest.read_bytes().replace(b"\n", b"\r\n"))
        self.run_joiner()
        self.assertEqual((self.joiner / NAME).read_bytes(), self.iso)


class WindowsCompatibilityChecks(unittest.TestCase):
    """PS2 compatibility checks do not claim execution on a Windows host."""

    def setUp(self):
        folder = ROOT / "scripts/joiner"
        self.ps = (folder / "Join-SolarOS.ps1").read_text(encoding="ascii")
        self.cmd = (folder / "Join-SolarOS.cmd").read_text(encoding="ascii")

    def test_windows_uses_full_extracted_ps1_path_with_file_switch(self):
        self.assertIn('-File "%~dp0Join-SolarOS.ps1"', self.cmd)
        self.assertNotIn("-Command", self.cmd)
        check = self.cmd.index('if not exist "%~dp0Join-SolarOS.ps1"')
        self.assertLess(check, self.cmd.index("powershell.exe"))
        self.assertIn("Extract ALL files", self.cmd)
        self.assertIn('if not exist "%~dp0' + MANIFEST + '"', self.cmd)

    def test_powershell_avoids_newer_powershell_and_dotnet_features(self):
        for unsupported in ("Get-FileHash", "ConvertFrom-Json", "ConvertTo-Json", "IsNullOrWhiteSpace", "[ordered]", "$PSScriptRoot", ".CopyTo(", ".Dispose("):
            with self.subTest(feature=unsupported):
                self.assertNotIn(unsupported.lower(), self.ps.lower())
        self.assertIn("[System.Security.Cryptography.SHA256]::Create()", self.ps)
        self.assertIn(".ComputeHash($stream)", self.ps)
        self.assertIn("$algorithm.Clear()", self.ps)
        self.assertIn("$source.Read($buffer", self.ps)
        self.assertIn("$destination.Write($buffer", self.ps)
        self.assertNotIn("ReadAllBytes", self.ps)

    def test_windows_validates_before_create_and_verifies_before_nooverwrite_move(self):
        self.assertLess(self.ps.index("(Get-Sha256 $partPath)"), self.ps.index("[System.IO.FileMode]::CreateNew"))
        self.assertLess(self.ps.index("(Get-Sha256 $temporaryPath)"), self.ps.index("[System.IO.File]::Move($temporaryPath, $outputPath)"))
        self.assertIn("[System.IO.FileShare]::None", self.ps)
        self.assertIn("[System.IO.File]::Delete($temporaryPath)", self.ps)
        self.assertIn("Output already exists and will not be overwritten", self.ps)

    def test_windows_uses_exact_manifest_names_and_complete_folder_candidates(self):
        self.assertIn(MANIFEST, self.ps)
        self.assertIn("$fields[1] -cne $expectedName", self.ps)
        self.assertIn("$sum -ne $isoSize", self.ps)
        self.assertIn("Split-Path -Parent $ScriptFolder", self.ps)
        self.assertIn("$env:USERPROFILE, 'Downloads'", self.ps)
        self.assertIn("$missing.Count -eq 0", self.ps)


if __name__ == "__main__":
    unittest.main()
