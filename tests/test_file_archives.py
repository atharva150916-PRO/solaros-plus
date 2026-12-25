"""Exercise archive jobs through Qt, including cancellation and GUI updates."""
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))
from PyQt5.QtCore import QPoint, QTimer
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication
from originos import files
from originos.archives import ArchiveCancelled
from originos.common import apply_style


class FileArchiveUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.archive = self.root / "example.zip"
        with zipfile.ZipFile(self.archive, "w") as output:
            output.writestr("nested/readme", b"archive contents")
        self.window = files.FileAgent(self.root)
        self.window.selected_paths = lambda: [self.archive]
        self.addCleanup(self.window.close)

    def wait_for_jobs(self):
        deadline = time.monotonic() + 5
        while self.window._archive_jobs and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertFalse(self.window._archive_jobs, "Archive worker did not finish")

    def test_worker_extracts_and_reports_destination(self):
        with mock.patch.object(files.QMessageBox, "information") as information:
            self.window.extract_selected()
            self.assertTrue(self.window._archive_jobs)
            self.wait_for_jobs()
        self.assertEqual((self.root / "example/nested/readme").read_bytes(), b"archive contents")
        self.assertTrue(self.archive.exists())
        self.assertIn(str(self.root / "example"), information.call_args.args[2])

    def test_gui_timer_runs_while_extraction_is_waiting_in_worker(self):
        release = threading.Event()
        heartbeat = []
        def extraction(path, progress, cancel):
            self.assertTrue(release.wait(timeout=3), "GUI timer was blocked")
            progress(1, 1, "Complete")
            return self.root / "example"
        def tick():
            heartbeat.append(True)
            release.set()
        with mock.patch.object(files, "extract_archive", side_effect=extraction), mock.patch.object(files.QMessageBox, "information"):
            self.window.extract_selected()
            QTimer.singleShot(20, tick)
            self.wait_for_jobs()
        self.assertTrue(heartbeat)

    def test_window_close_cancels_worker_before_closing(self):
        began = threading.Event()
        def extraction(path, progress, cancel):
            began.set()
            deadline = time.monotonic() + 3
            while not cancel():
                if time.monotonic() > deadline:
                    raise AssertionError("Close failed to request cancellation")
                threading.Event().wait(0.005)
            raise ArchiveCancelled("cancelled")
        with mock.patch.object(files, "extract_archive", side_effect=extraction):
            self.window.extract_selected()
            self.assertTrue(began.wait(timeout=1))
            self.window.close()
            self.assertTrue(self.window._close_after_extraction)
            self.wait_for_jobs()

    def test_missing_archive_tool_error_reaches_ui(self):
        from originos.archives import ArchiveError
        with mock.patch.object(files, "extract_archive", side_effect=ArchiveError("Install p7zip-full")), mock.patch.object(files.QMessageBox, "warning") as warning:
            self.window.extract_selected()
            self.wait_for_jobs()
        self.assertIn("p7zip-full", warning.call_args.args[2])

    def test_context_menu_explains_isolated_destination(self):
        actions = []
        def inspect(menu, point):
            actions.extend(menu.actions())
        with mock.patch.object(files.QMenu, "exec_", inspect):
            self.window._context_menu(self.window.tree, QPoint(-1, -1))
        extract = next(action for action in actions if action.text() == "Extract Here")
        self.assertIn("new 'example' folder", extract.toolTip())

    def test_light_created_window_retains_dark_css_template(self):
        apply_style(self.app, {"theme": "daylight-orbit"})
        window = files.FileAgent(self.root)
        try:
            self.assertEqual(window.storage_tip.property("solarosStyleTemplate"), "color: #a7b5cb; font-size: 11px; padding: 8px; line-height: 1.4;")
            apply_style(self.app, {"theme": "deep-space"})
            from originos.common import COLORS
            self.assertIn(COLORS["muted"], window.storage_tip.styleSheet())
        finally:
            window.close()


if __name__ == "__main__":
    unittest.main()
