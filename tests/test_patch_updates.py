"""Headless Qt feature-updater checks; no network or privileged commands."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rootfs/usr/lib/originos"))
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtTest import QSignalSpy
from PyQt5.QtWidgets import QApplication, QMessageBox
from originos.patch_updates import PatchRunner, SolarUpdaterWindow


class FakeRunner(QObject):
    progress_event = pyqtSignal(object)
    finished = pyqtSignal(str, object)
    def __init__(self):
        super().__init__()
        self.calls = []
    def start(self, command, arguments=None):
        self.calls.append((command, arguments))
        return True


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.runner = FakeRunner()
        self.window = SolarUpdaterWindow(runner=self.runner, available=True, configured=False)

    def tearDown(self):
        self.window._busy = False
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()

    def test_unconfigured_is_truthful_and_never_auto_checks(self):
        self.app.processEvents()
        self.assertEqual(self.runner.calls, [])
        self.assertIn("No update channel configured", self.window.state_label.text())
        self.assertFalse(self.window.check_button.isEnabled())
        self.assertTrue(self.window.local_button.isEnabled())

    def test_only_configured_channel_auto_checks(self):
        self.window.close()
        self.window = SolarUpdaterWindow(runner=self.runner, available=True, configured=True)
        self.app.processEvents()
        self.assertEqual(self.runner.calls, [("check", None)])
        self.assertFalse(self.window.local_button.isEnabled())

    def test_download_apply_and_progress_states(self):
        self.window._configured = True
        self.window._finished("check", {"ok": True, "state": "available", "manifest": {"version": "0.3.0"}, "installed_version": "0.2.0", "message": "Available"})
        self.assertTrue(self.window.download_button.isEnabled())
        self.assertFalse(self.window.apply_button.isEnabled())
        self.window.download_button.click()
        self.assertEqual(self.runner.calls[-1], ("download", None))
        self.runner.progress_event.emit({"state": "downloading", "progress": 42, "message": "Downloading…"})
        self.assertEqual(self.window.progress.value(), 42)
        self.runner.finished.emit("download", {"ok": True, "state": "downloaded", "message": "Verified"})
        self.assertTrue(self.window.apply_button.isEnabled())
        with patch("originos.patch_updates.QMessageBox.question", return_value=QMessageBox.Yes):
            self.window.apply_button.click()
        self.assertEqual(self.runner.calls[-1], ("install", None))
        self.assertFalse(self.window.apply_button.isEnabled())
        self.runner.finished.emit("install", {"ok": False, "error": "Partially installed"})
        self.assertEqual(self.window.message_label.text(), "Partially installed")
        self.assertFalse(self.window.apply_button.isEnabled())

    def test_manual_install_passes_explicit_companion_hash(self):
        with tempfile.TemporaryDirectory() as work:
            package = Path(work) / "SolarOS-plus.deb"
            package.write_bytes(b"fixture")
            digest = "a" * 64
            package.with_name(package.name + ".sha256").write_text(digest + "  " + package.name + "\n")
            with patch("originos.patch_updates.QFileDialog.getOpenFileName", return_value=(str(package), "")), patch("originos.patch_updates.QMessageBox.warning", return_value=QMessageBox.Yes) as warning:
                self.window.local_button.click()
            self.assertIn("does not prove who published", warning.call_args[0][2])
            self.assertEqual(self.runner.calls[-1], ("install-local", [str(package), "--sha256", digest]))

    def test_rejected_manual_trust_confirmation_does_not_install(self):
        with tempfile.TemporaryDirectory() as work:
            package = Path(work) / "SolarOS-plus.deb"
            package.write_bytes(b"fixture")
            package.with_name(package.name + ".sha256").write_text("a" * 64)
            with patch("originos.patch_updates.QFileDialog.getOpenFileName", return_value=(str(package), "")), patch("originos.patch_updates.QMessageBox.warning", return_value=QMessageBox.Cancel):
                self.window.local_button.click()
            self.assertEqual(self.runner.calls, [])

    def test_busy_window_stays_open(self):
        self.window.show()
        self.window._start("check")
        self.assertFalse(self.window.close())
        self.assertTrue(self.window.isVisible())
        self.assertIn("Keep this window open", self.window.message_label.text())

    def test_process_protocol_reads_progress_without_blocking_ui(self):
        with tempfile.TemporaryDirectory() as work:
            helper = Path(work) / "helper"
            helper.write_text('#!/usr/bin/python3\nimport json\nprint("not json")\nprint(json.dumps({"state":"checking","progress":32,"message":"Checking"}))\nprint(json.dumps({"ok":True,"state":"up_to_date","message":"Done"}))\n')
            helper.chmod(0o755)
            runner = PatchRunner()
            spy = QSignalSpy(runner.finished)
            events = QSignalSpy(runner.progress_event)
            with patch("originos.patch_updates.HELPER", helper):
                self.assertTrue(runner.start("check"))
                self.assertTrue(spy.wait(5000))
            self.assertEqual(spy[0][0], "check")
            self.assertTrue(spy[0][1]["ok"])
            self.assertEqual(events[0][0]["progress"], 32)


if __name__ == "__main__":
    unittest.main()
