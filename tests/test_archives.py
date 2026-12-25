"""Archive boundary tests use only temporary directories and fake tool output."""
import dataclasses
import io
import gzip
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))
from originos import archives


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def zip(self, entries, name="sample.zip", compression=zipfile.ZIP_STORED):
        path = self.root / name
        with zipfile.ZipFile(path, "w", compression=compression) as output:
            for filename, data in entries:
                output.writestr(filename, data)
        return path

    def tar(self, name, content=b"data", kind=tarfile.REGTYPE, link="", filename="sample.tar.gz"):
        path = self.root / filename
        with tarfile.open(path, "w:gz") as output:
            member = tarfile.TarInfo(name)
            member.type = kind
            member.linkname = link
            member.size = len(content) if kind == tarfile.REGTYPE else 0
            output.addfile(member, io.BytesIO(content) if member.size else None)
        return path

    def assert_no_output(self, archive):
        self.assertTrue(archive.exists())
        self.assertEqual([archive], list(self.root.iterdir()))

    def test_zip_extracts_nested_files_and_keeps_source(self):
        archive = self.zip([("folder/readme.txt", b"hello"), ("empty/", b"")])
        reports = []
        target = archives.extract_archive(archive, lambda *args: reports.append(args))
        self.assertEqual(target, self.root / "sample")
        self.assertEqual((target / "folder/readme.txt").read_bytes(), b"hello")
        self.assertTrue((target / "empty").is_dir())
        self.assertTrue(archive.exists())
        self.assertEqual(reports[-1], (5, 5, "Complete"))

    def test_existing_directory_and_contents_are_never_replaced(self):
        archive = self.zip([("keep.txt", b"new")])
        existing = self.root / "sample"
        existing.mkdir()
        (existing / "keep.txt").write_text("original")
        target = archives.extract_archive(archive)
        self.assertEqual(target.name, "sample (2)")
        self.assertEqual((existing / "keep.txt").read_text(), "original")
        self.assertEqual((target / "keep.txt").read_bytes(), b"new")

    def test_existing_file_and_symlink_are_never_replaced(self):
        archive = self.zip([("item", b"data")])
        (self.root / "sample").write_text("keep")
        (self.root / "sample (2)").symlink_to(self.root / "sample")
        target = archives.extract_archive(archive)
        self.assertEqual(target.name, "sample (3)")
        self.assertEqual((self.root / "sample").read_text(), "keep")
        self.assertTrue((self.root / "sample (2)").is_symlink())

    def test_gzip_tar_extracts(self):
        archive = self.tar("./nested/example", b"tar contents")
        target = archives.extract_archive(archive)
        self.assertEqual((target / "nested/example").read_bytes(), b"tar contents")

    def test_zip_path_traversal_variants_rejected_before_writing(self):
        for name in ("../escape", "/absolute", "a/../../escape", "C:/escape", "C:escape", "a\\..\\escape", "//server/share", "a\nunsafe"):
            with self.subTest(name=name):
                archive = self.zip([("fine.txt", b"safe"), (name, b"bad")])
                with self.assertRaises(archives.ArchiveError):
                    archives.extract_archive(archive)
                self.assert_no_output(archive)

    def test_tar_absolute_and_parent_paths_are_rejected(self):
        for name in ("../../escape", "/tmp/escape", "nested/../escape"):
            with self.subTest(name=name):
                archive = self.tar(name)
                with self.assertRaises(archives.ArchiveError):
                    archives.extract_archive(archive)
                self.assert_no_output(archive)

    def test_tar_links_and_devices_are_rejected(self):
        for kind, link in ((tarfile.SYMTYPE, "../../escape"), (tarfile.LNKTYPE, "/tmp/escape"),
                           (tarfile.SYMTYPE, "internal"), (tarfile.FIFOTYPE, ""), (tarfile.CHRTYPE, "")):
            with self.subTest(kind=kind):
                archive = self.tar("entry", kind=kind, link=link)
                with self.assertRaises(archives.ArchiveError):
                    archives.extract_archive(archive)
                self.assert_no_output(archive)

    def test_oversized_tar_member_is_rejected_before_decompression(self):
        archive = self.root / "sample.tar.gz"
        member = tarfile.TarInfo("huge")
        member.size = 10 ** 12
        archive.write_bytes(gzip.compress(member.tobuf() + b"\0" * 1024))
        with self.assertRaisesRegex(archives.ArchiveError, "size limit"):
            archives.extract_archive(archive)
        self.assert_no_output(archive)

    def test_oversized_pax_metadata_is_rejected_before_allocation(self):
        archive = self.root / "sample.tar.gz"
        member = tarfile.TarInfo("PaxHeader")
        member.type = tarfile.XHDTYPE
        member.size = 10 ** 12
        archive.write_bytes(gzip.compress(member.tobuf(format=tarfile.GNU_FORMAT) + b"\0" * 1024))
        with self.assertRaisesRegex(archives.ArchiveError, "metadata record"):
            archives.extract_archive(archive)
        self.assert_no_output(archive)

    def test_tar_metadata_has_an_aggregate_quota(self):
        archive = self.tar("x" * 110)
        limits = dataclasses.replace(archives.DEFAULT_LIMITS, max_listing_bytes=1024)
        with self.assertRaisesRegex(archives.ArchiveError, "metadata safety limit"):
            archives.extract_archive(archive, limits=limits)
        self.assert_no_output(archive)

    def test_zip_symlink_is_rejected(self):
        member = zipfile.ZipInfo("escape")
        member.create_system = 3
        member.external_attr = (stat.S_IFLNK | 0o777) << 16
        archive = self.zip([(member, b"../outside")])
        with self.assertRaises(archives.ArchiveError):
            archives.extract_archive(archive)
        self.assert_no_output(archive)

    def test_duplicate_and_file_directory_conflicts_are_rejected(self):
        for names in (("same", "same"), ("same", "same/child"), ("same/child", "same"), ("same/", "same")):
            with self.subTest(names=names), mock.patch("warnings.warn"):
                archive = self.zip([(name, b"content") for name in names])
                with self.assertRaises(archives.ArchiveError):
                    archives.extract_archive(archive)
                self.assert_no_output(archive)

    def test_file_total_and_entry_quotas(self):
        archive = self.zip([("one", b"123456"), ("two", b"123456")])
        for values in ({"max_file_bytes": 5}, {"max_total_bytes": 10}, {"max_members": 1}, {"max_listing_bytes": 1}):
            with self.subTest(values=values):
                limits = dataclasses.replace(archives.DEFAULT_LIMITS, **values)
                with self.assertRaises(archives.ArchiveError):
                    archives.extract_archive(archive, limits=limits)
                self.assert_no_output(archive)

    def test_compression_bomb_is_refused(self):
        archive = self.zip([("zeros", b"0" * 200000)], compression=zipfile.ZIP_DEFLATED)
        limits = dataclasses.replace(archives.DEFAULT_LIMITS, max_ratio=20)
        with self.assertRaises(archives.ArchiveError):
            archives.extract_archive(archive, limits=limits)
        self.assert_no_output(archive)

    def test_cancel_removes_partial_tree_and_preserves_archive(self):
        archive = self.zip([("large", b"x" * 300000)])
        cancelled = False
        def progress(done, total, member):
            nonlocal cancelled
            cancelled = done > 0
        with self.assertRaises(archives.ArchiveCancelled):
            archives.extract_archive(archive, progress, lambda: cancelled)
        self.assert_no_output(archive)

    def test_insufficient_disk_space_has_no_partial_output(self):
        archive = self.zip([("one", b"data")])
        with mock.patch.object(archives.shutil, "disk_usage", return_value=mock.Mock(free=1)):
            with self.assertRaisesRegex(archives.ArchiveError, "free space"):
                archives.extract_archive(archive)
        self.assert_no_output(archive)

    def test_missing_7z_explains_package(self):
        archive = self.root / "sample.7z"
        archive.write_bytes(b"not a 7z")
        with mock.patch.object(archives.shutil, "which", return_value=None):
            with self.assertRaisesRegex(archives.ArchiveError, "p7zip-full"):
                archives.extract_archive(archive)
        self.assert_no_output(archive)

    def test_7z_listing_links_paths_and_oversized_members_are_rejected(self):
        archive = self.root / "sample.7z"
        archive.write_bytes(b"7z")
        for listing in ("Path = ../escape\nSize = 4\n", "Path = /escape\nSize = 4\n",
                        "Path = escape\nSize = 4\nSymbolic Link = ../../escape\n",
                        "Path = escape\nSize = 4\nHard Link = /escape\n",
                        "Path = escape\nSize = 4\nAttributes = A_ lrwxrwxrwx\n",
                        "Path = escape\nSize = 999999999999\n"):
            with self.subTest(listing=listing):
                def fake(command, output, *args):
                    output(listing.encode())
                    return len(listing)
                with mock.patch.object(archives.shutil, "which", return_value="7z"), mock.patch.object(archives, "_tool_output", side_effect=fake):
                    with self.assertRaises(archives.ArchiveError):
                        archives.extract_archive(archive)
                self.assert_no_output(archive)

    def test_7z_streams_member_bytes_without_filesystem_output_switch(self):
        archive = self.root / "sample.7z"
        archive.write_bytes(b"7z archive")
        calls = []
        def fake(command, output, max_bytes, *args):
            calls.append(command)
            data = b"Path = folder/data\nSize = 4\nAttributes = A_ -rw-------\n\n" if command[1] == "l" else b"data"
            self.assertLessEqual(len(data), max_bytes)
            output(data)
            return len(data)
        with mock.patch.object(archives.shutil, "which", return_value="/usr/bin/7z"), mock.patch.object(archives, "_tool_output", side_effect=fake):
            target = archives.extract_archive(archive)
        self.assertEqual((target / "folder/data").read_bytes(), b"data")
        extraction = calls[1]
        self.assertIn("-so", extraction)
        self.assertIn("-spd", extraction)
        self.assertIn("--", extraction)
        self.assertFalse(any(arg.startswith("-o") for arg in extraction))

    @unittest.skipUnless(shutil.which("7z") or shutil.which("7zz"), "7z not installed")
    def test_real_7z_extracts_filenames_with_wildcards_and_spaces(self):
        tool = shutil.which("7z") or shutil.which("7zz")
        source = self.root / "input"
        source.mkdir()
        (source / "a [x] space.txt").write_text("real 7z content")
        archive = self.root / "real.7z"
        subprocess.run([tool, "a", str(archive), "."], cwd=source, stdout=subprocess.DEVNULL, check=True)
        target = archives.extract_archive(archive)
        self.assertEqual((target / "a [x] space.txt").read_text(), "real 7z content")


if __name__ == "__main__":
    unittest.main()
