"""Trash operations use only isolated temporary files, never the host's Trash."""
from dataclasses import replace
import errno
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rootfs/usr/lib/originos"))
from originos.trash import TrashError, TrashRoot, TrashStore


class TrashStoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solaros-trash-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.data = self.root / "data"
        self.store = TrashStore(self.data, mount_points=())

    def source(self, name="notes.txt", contents="keep these notes"):
        path = self.root / name
        path.write_text(contents)
        return path

    def trashed(self, name="notes.txt"):
        source = self.source(name)
        self.store.move(source)
        return source, self.store.entries()[0]

    def test_empty_read_does_not_create_any_trash_directories(self):
        self.assertEqual(self.store.entries(), ())
        self.assertFalse(self.data.exists())

    def test_real_move_and_restore_keep_contents_original_name_and_deletion_date(self):
        for name in ("notes.txt", "café with spaces.txt", "line\nbreak.txt"):
            with self.subTest(name=name):
                source, entry = self.trashed(name)
                self.assertFalse(source.exists())
                self.assertEqual(entry.original_path, source)
                self.assertTrue(entry.can_restore)
                self.assertRegex(entry.deleted, r"^\d{4}-\d{2}-\d{2}T")
                self.assertEqual(self.store.restore(entry), source)
                self.assertEqual(source.read_text(), "keep these notes")
                self.assertEqual(self.store.entries(), ())

    def test_restore_refuses_file_and_symlink_collisions_without_overwrite(self):
        source, entry = self.trashed()
        source.write_text("new original")
        with self.assertRaises(FileExistsError):
            self.store.restore(entry)
        self.assertEqual(source.read_text(), "new original")
        source.unlink()
        outside = self.source("outside.txt", "outside stays")
        source.symlink_to(outside)
        with self.assertRaises(FileExistsError):
            self.store.restore(entry)
        self.assertEqual(outside.read_text(), "outside stays")
        self.assertEqual(len(self.store.entries()), 1)

    def test_symlinked_restore_parent_is_refused_and_trash_is_kept(self):
        original = self.root / "folder"
        original.mkdir()
        source = original / "note"
        source.write_text("original")
        self.store.move(source)
        entry = self.store.entries()[0]
        original.rmdir()
        outside = self.root / "outside"
        outside.mkdir()
        original.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.store.restore(entry)
        self.assertFalse((outside / "note").exists())
        self.assertTrue((entry.root.path / "files" / entry.trash_name).exists())

    def test_directory_and_symlink_permanent_deletion_never_follows_outside_target(self):
        outside = self.source("outside.txt", "precious")
        folder = self.root / "folder"
        folder.mkdir()
        (folder / "nested").mkdir()
        (folder / "nested/file").write_text("delete this")
        (folder / "outside-link").symlink_to(outside)
        self.store.move(folder)
        self.store.remove(self.store.entries()[0])
        self.assertEqual(outside.read_text(), "precious")
        link = self.root / "another-link"
        link.symlink_to(outside)
        self.store.move(link)
        self.store.remove(self.store.entries()[0])
        self.assertEqual(outside.read_text(), "precious")
        self.assertEqual(self.store.entries(), ())

    def test_orphan_file_and_stale_or_corrupt_metadata_can_be_removed_safely(self):
        _, entry = self.trashed()
        trash = entry.root.path
        (trash / "info" / (entry.trash_name + ".trashinfo")).unlink()
        (trash / "files/orphan-folder").mkdir()
        (trash / "files/orphan-folder/child").write_text("orphan")
        (trash / "info/stale.trashinfo").write_text("[Trash Info]\nPath=/missing/original\nDeletionDate=2026-12-05T10:00:00\n")
        (trash / "files/corrupt").write_text("corrupt metadata payload")
        (trash / "info/corrupt.trashinfo").write_text("not an ini file")
        rows = self.store.entries()
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(not row.can_restore for row in rows))
        for row in rows:
            self.store.remove(row)
        self.assertEqual(self.store.entries(), ())

    def test_symlink_metadata_is_not_read_and_only_link_is_deleted(self):
        _, entry = self.trashed()
        metadata = entry.root.path / "info" / (entry.trash_name + ".trashinfo")
        outside = self.source("private.txt", "do not read or delete")
        metadata.unlink()
        metadata.symlink_to(outside)
        replacement = self.store.entries()[0]
        self.assertFalse(replacement.can_restore)
        self.store.remove(replacement)
        self.assertEqual(outside.read_text(), "do not read or delete")

    def test_replaced_item_after_confirmation_is_refused(self):
        _, entry = self.trashed()
        path = entry.root.path / "files" / entry.trash_name
        moved = path.with_name("earlier-item")
        path.rename(moved)
        path.write_text("a different item")
        with self.assertRaisesRegex(TrashError, "changed"):
            self.store.remove(entry)
        self.assertEqual(path.read_text(), "a different item")
        self.assertEqual(moved.read_text(), "keep these notes")

    def test_caller_cannot_select_an_arbitrary_normal_folder_for_delete(self):
        source, entry = self.trashed()
        outside = self.root / "outside"
        (outside / "files").mkdir(parents=True)
        (outside / "info").mkdir()
        (outside / "files" / entry.trash_name).write_text("precious")
        spoof = replace(entry, root=TrashRoot(outside))
        with self.assertRaises(TrashError):
            self.store.remove(spoof)
        self.assertEqual((outside / "files" / entry.trash_name).read_text(), "precious")
        self.assertFalse(source.exists())

    def test_symlinked_trash_root_or_files_directory_is_refused(self):
        self.data.mkdir()
        outside = self.root / "outside"
        outside.mkdir()
        (self.data / "Trash").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.store.move(self.source())
        self.assertEqual(list(outside.iterdir()), [])
        (self.data / "Trash").unlink()
        self.store.move(self.source("second"))
        trash = self.data / "Trash"
        (trash / "files").rename(trash / "saved-files")
        (trash / "files").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            self.store.entries()
        self.assertEqual(list(outside.iterdir()), [])

    def test_mounted_trash_accepts_private_owned_root_and_relative_original_path(self):
        volume = self.root / "volume"
        trash = volume / (".Trash-" + str(os.getuid()))
        for path in (trash / "files", trash / "info"):
            path.mkdir(parents=True, mode=0o700)
        (trash / "files/deleted").write_text("volume contents")
        (trash / "info/deleted.trashinfo").write_text("[Trash Info]\nPath=Documents/deleted\nDeletionDate=2026-12-05T10:00:00\n")
        (volume / "Documents").mkdir()
        store = TrashStore(self.data, mount_points=(volume,))
        entry = store.entries()[0]
        self.assertEqual(entry.original_path, volume / "Documents/deleted")
        store.restore(entry)
        self.assertEqual((volume / "Documents/deleted").read_text(), "volume contents")

    def test_inaccessible_mount_does_not_hide_home_or_accessible_volume_trash(self):
        self.trashed("home-note")
        volume = self.root / "volume"
        trash = volume / (".Trash-" + str(os.getuid()))
        for path in (trash / "files", trash / "info"):
            path.mkdir(parents=True, mode=0o700)
        (trash / "files/usb-note").write_text("volume contents")
        protected = Path("/run/credentials/getty@tty1.service")
        denied = {protected / (".Trash-" + str(os.getuid())), protected / ".Trash"}
        original_lstat = Path.lstat
        original_stat = Path.stat
        def lstat(path, *args, **kwargs):
            if path in denied:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return original_lstat(path, *args, **kwargs)
        def stat_path(path, *args, **kwargs):
            if path in denied:
                raise PermissionError(errno.EACCES, "Permission denied", str(path))
            return original_stat(path, *args, **kwargs)
        store = TrashStore(self.data, mount_points=(protected, volume))
        with mock.patch.object(Path, "lstat", lstat), mock.patch.object(Path, "stat", stat_path):
            # Reproduce the original is_dir() probe's actual failure, rather
            # than mocking only the replacement lstat() implementation.
            with self.assertRaises(PermissionError):
                (protected / (".Trash-" + str(os.getuid()))).is_dir()
            entries = store.entries()
        self.assertEqual({entry.name for entry in entries}, {"home-note", "usb-note"})
        self.assertEqual({entry.root.path for entry in entries}, {self.store.home_root.path, trash})

    def test_mountinfo_skips_system_mounts_but_keeps_real_volume_and_escaped_path(self):
        text = ("20 1 0:20 / /proc rw - proc proc rw\n"
                "21 1 0:21 / /sys rw - sysfs sysfs rw\n"
                "22 1 0:22 / /run/credentials/getty@tty1.service ro - tmpfs tmpfs ro\n"
                "23 1 8:17 / /media/alex/USB\\040Drive rw - vfat /dev/sdb1 rw\n"
                "24 1 8:18 / /mnt/extra rw shared:2 - ext4 /dev/sdb2 rw\n")
        store = TrashStore(self.data)
        original_read = Path.read_text
        def read_text(path, *args, **kwargs):
            return text if path == Path("/proc/self/mountinfo") else original_read(path, *args, **kwargs)
        with mock.patch.object(Path, "read_text", read_text):
            self.assertEqual(set(store._mounted_points()), {Path("/media/alex/USB Drive"), Path("/mnt/extra")})

    def test_unreadable_home_trash_still_raises(self):
        self.trashed()
        store = TrashStore(self.data, mount_points=())
        original_open = store._open_root
        def open_root(root):
            if root == store.home_root:
                raise PermissionError(errno.EACCES, "Permission denied", str(root.path))
            return original_open(root)
        with mock.patch.object(store, "_open_root", side_effect=open_root):
            with self.assertRaises(PermissionError):
                store.entries()

    def test_cross_volume_restore_copies_then_publishes_without_following_symlinks(self):
        outside = self.source("outside", "precious")
        source = self.root / "folder"
        source.mkdir()
        (source / "file").write_bytes(b"restored contents")
        (source / "link").symlink_to(outside)
        self.store.move(source)
        entry = self.store.entries()[0]
        real_rename = self.store._rename_noreplace
        calls = []
        def rename(*arguments):
            calls.append(arguments)
            if len(calls) == 1:
                raise OSError(errno.EXDEV, "fixture cross-device rename")
            return real_rename(*arguments)
        with mock.patch.object(self.store, "_rename_noreplace", side_effect=rename):
            self.store.restore(entry)
        self.assertEqual((source / "file").read_bytes(), b"restored contents")
        self.assertTrue((source / "link").is_symlink())
        self.assertEqual(outside.read_text(), "precious")
        self.assertEqual(self.store.entries(), ())
        self.assertEqual(list(self.root.glob(".solaros-restore-*")), [])

    def test_cross_volume_failure_keeps_original_trash_and_removes_partial_copy(self):
        source, entry = self.trashed()
        with mock.patch.object(self.store, "_rename_noreplace", side_effect=OSError(errno.EXDEV, "fixture")), mock.patch.object(self.store, "_copy_at", side_effect=OSError("fixture copy error")):
            with self.assertRaises(OSError):
                self.store.restore(entry)
        self.assertFalse(source.exists())
        self.assertEqual(len(self.store.entries()), 1)
        self.assertEqual(list(self.root.glob(".solaros-restore-*")), [])

    def test_cross_volume_temporary_collision_is_never_deleted(self):
        source, entry = self.trashed()
        existing = self.root / ".solaros-restore-fixed"
        existing.mkdir()
        (existing / "precious").write_text("keep this")
        with mock.patch.object(self.store, "_rename_noreplace", side_effect=OSError(errno.EXDEV, "fixture")), mock.patch("originos.trash.uuid.uuid4", return_value=mock.Mock(hex="fixed")):
            with self.assertRaises(FileExistsError):
                self.store.restore(entry)
        self.assertEqual((existing / "precious").read_text(), "keep this")
        self.assertFalse(source.exists())
        self.assertEqual(len(self.store.entries()), 1)


from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMessageBox
from originos import files


class TrashUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="solaros-trash-ui-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = TrashStore(self.root / "data", mount_points=())
        self.window = files.FileAgent(self.root, trash_store=self.store)
        self.addCleanup(self.window.close)

    def add(self, name):
        source = self.root / name
        source.write_text("contents of " + name)
        self.store.move(source)
        return source

    def wait_job(self):
        deadline = time.monotonic() + 5
        while self.window._trash_job is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(self.window._trash_job)

    def test_sidebar_opens_empty_trash_and_normal_navigation_keeps_free_space(self):
        button = next(button for button, path in self.window.place_buttons if path == files.TRASH_LOCATION)
        button.click()
        self.assertTrue(self.window.in_trash)
        self.assertEqual(self.window.path_bar.text(), files.TRASH_LOCATION)
        self.assertEqual(self.window.trash_view.topLevelItemCount(), 0)
        self.assertFalse(self.window.empty_trash_button.isEnabled())
        self.assertFalse((self.root / "data").exists())
        self.window.go_back()
        self.assertFalse(self.window.in_trash)
        self.assertIn("GiB free", self.window.status_label.text())
        self.window.go_forward()
        self.assertTrue(self.window.in_trash)

    def test_selected_delete_cancel_keeps_files_and_does_not_start_job(self):
        self.add("notes.txt")
        self.window.show_trash()
        self.window.trash_view.topLevelItem(0).setSelected(True)
        with mock.patch.object(self.window, "_confirm_trash", return_value=False) as confirmation:
            self.window.delete_selected_permanently()
        self.assertEqual(len(self.store.entries()), 1)
        self.assertIsNone(self.window._trash_job)
        self.assertIn("cannot be undone", confirmation.call_args.args[1])

    def test_selected_delete_and_restore_work_through_background_gui_actions(self):
        source = self.add("notes.txt")
        self.window.show_trash()
        self.window.trash_view.topLevelItem(0).setSelected(True)
        self.window.restore_button.click()
        self.wait_job()
        self.assertTrue(source.exists())
        self.assertEqual(self.window.trash_view.topLevelItemCount(), 0)
        self.add("other.txt")
        self.window.refresh_view()
        self.window.trash_view.topLevelItem(0).setSelected(True)
        with mock.patch.object(self.window, "_confirm_trash", return_value=True):
            self.window.delete_button.click()
            self.wait_job()
        self.assertEqual(self.store.entries(), ())

    def test_empty_trash_confirms_all_items_including_search_hidden_items(self):
        self.add("visible.txt")
        self.add("hidden.txt")
        self.window.show_trash()
        self.window.search.setText("visible")
        with mock.patch.object(self.window, "_confirm_trash", return_value=False):
            self.window.empty_trash()
        self.assertEqual(len(self.store.entries()), 2)
        with mock.patch.object(self.window, "_confirm_trash", return_value=True) as confirmation:
            self.window.empty_trash_button.click()
            self.wait_job()
        self.assertIn("all 2 items", confirmation.call_args.args[1])
        self.assertIn("hidden by your search", confirmation.call_args.args[1])
        self.assertEqual(self.store.entries(), ())

    def test_fresh_items_are_found_on_reopen_and_hidden_selection_is_cleared(self):
        self.window.show_trash()
        self.add("new.txt")
        self.window.refresh_view()
        self.assertEqual(self.window.trash_view.topLevelItemCount(), 1)
        self.window.trash_view.topLevelItem(0).setSelected(True)
        self.window.search.setText("different")
        self.assertEqual(self.window.selected_trash_entries(), [])
        self.assertFalse(self.window.delete_button.isEnabled())

    def test_trash_shortcuts_do_not_create_or_rename_regular_files(self):
        self.window.show_trash()
        with mock.patch.object(self.window, "_prompt_name") as prompt:
            self.window.create_folder()
            self.window.rename_selected()
        prompt.assert_not_called()
        self.assertEqual(self.window.selected_paths(), [])
        self.window.go_up()
        self.assertTrue(self.window.in_trash)


if __name__ == "__main__":
    unittest.main()
