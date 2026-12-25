"""Qt USB workflows use fake processes; no drives or definitions are changed."""
from dataclasses import replace
import json
import os
from pathlib import Path
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))
from PyQt5.QtCore import QObject, QProcess, Qt, pyqtSignal
from PyQt5.QtGui import QCloseEvent
from PyQt5.QtWidgets import QApplication, QDialog, QDialogButtonBox, QMessageBox
from originos import usb_manager as ui
from originos.usb_backend import UsbError, UsbVolume


class FakeProcess(QObject):
    started = pyqtSignal()
    readyReadStandardOutput = pyqtSignal()
    readyReadStandardError = pyqtSignal()
    errorOccurred = pyqtSignal(int)
    finished = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.command = None
        self.stdin = bytearray()
        self.stdout = b""
        self.stderr = b""
        self.terminated = self.killed = self.input_closed = False
        self.running = False

    def setWorkingDirectory(self, directory):
        self.directory = directory

    def setProcessChannelMode(self, mode):
        self.channel_mode = mode

    def start(self, program, arguments):
        self.command = (program, arguments)
        self.running = True
        self.started.emit()

    def write(self, raw):
        self.stdin.extend(raw)

    def closeWriteChannel(self):
        self.input_closed = True

    def readAllStandardOutput(self):
        raw, self.stdout = self.stdout, b""
        return raw

    def readAllStandardError(self):
        raw, self.stderr = self.stderr, b""
        return raw

    def state(self):
        return QProcess.Running if self.running else QProcess.NotRunning

    def terminate(self):
        self.terminated = True

    def kill(self):
        self.killed = True

    def complete(self, code=0, output=b"", status=QProcess.NormalExit):
        self.stdout += output
        self.running = False
        self.finished.emit(code, status)


class USBManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.volume = UsbVolume("/dev/sdb1", "TRAVEL", "USB stick", 8 * 1024 ** 3,
                                "vfat", "", "a" * 64, False)
        self.mounted = replace(self.volume, mountpoint="/media/test/TRAVEL")
        self.processes = []
        self.opened = []
        self.threads = []
        self.volumes = [self.volume]
        self.ready = True
        def reader():
            self.threads.append(threading.get_ident())
            return tuple(self.volumes)
        def mounter(volume):
            self.threads.append(threading.get_ident())
            return self.mounted
        def scanner(volume, *, mode):
            self.threads.append(threading.get_ident())
            self.assertEqual(volume, self.mounted)
            self.assertIn(mode, ("quick", "full"))
            return ["clamscan", "--recursive", "--", volume.mountpoint]
        def process_factory(parent):
            process = FakeProcess(parent)
            self.processes.append(process)
            return process
        self.window = ui.USBManagerWindow(self.opened.append, reader=reader,
            mounter=mounter, scanner=scanner, definitions=lambda: self.ready,
            process_factory=process_factory, auto_refresh=False)
        self.window.refresh_devices()
        self.wait_for(lambda: not self.window.busy)

    def tearDown(self):
        if self.window._process:
            self.window._process.complete(2)
        self.wait_for(lambda: self.window._worker is None)
        self.window.close()
        self.app.processEvents()

    def wait_for(self, condition):
        deadline = time.monotonic() + 3
        while not condition() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.001)
        self.app.processEvents()
        self.assertTrue(condition(), "Asynchronous USB operation did not finish")

    def scan(self):
        self.window.scan_selected()
        self.wait_for(lambda: bool(self.processes))
        return self.processes[-1]

    def test_discovery_is_async_and_window_deletes_on_close(self):
        self.assertTrue(self.window.testAttribute(Qt.WA_DeleteOnClose))
        self.assertEqual(self.window.selected(), self.volume)
        self.assertTrue(self.window.open_button.isEnabled())
        self.assertTrue(self.window.scan_button.isEnabled())
        self.assertTrue(all(identity != threading.get_ident() for identity in self.threads))
        self.assertIn("Not mounted", self.window.details.text())

    def test_missing_definitions_has_download_action_and_blocks_scan(self):
        self.ready = False
        self.window.refresh_devices()
        self.wait_for(lambda: not self.window.busy)
        self.assertIn("missing", self.window.definitions_status.text())
        self.assertFalse(self.window.scan_button.isEnabled())
        self.assertTrue(self.window.definitions_button.isEnabled())
        self.window.scan_selected()
        self.assertEqual(self.processes, [])

    def test_open_mounts_and_delivers_mountpoint_to_file_agent(self):
        self.window.open_selected()
        self.wait_for(lambda: not self.window.busy)
        self.assertEqual(self.opened, [self.mounted.mountpoint])
        self.assertEqual(self.processes, [])
        self.assertTrue(all(identity != threading.get_ident() for identity in self.threads))

    def test_mount_failure_does_not_open_or_scan(self):
        self.window.mounter = Mock(side_effect=UsbError("Drive changed; refresh."))
        self.window.open_selected()
        self.wait_for(lambda: not self.window.busy)
        self.assertEqual(self.opened, [])
        self.assertEqual(self.window.status.text(), "Drive changed; refresh.")
        self.window.scan_selected()
        self.wait_for(lambda: not self.window.busy)
        self.assertEqual(self.processes, [])

    def test_scan_is_separate_process_and_zero_is_limited_assurance(self):
        process = self.scan()
        self.assertEqual(process.command, ("clamscan", ["--recursive", "--", self.mounted.mountpoint]))
        self.assertTrue(self.window.stop_button.isEnabled())
        self.assertFalse(self.window.format_button.isEnabled())
        self.assertIn("100 MiB", ui.SCAN_LIMITS)
        self.assertIn("unknown malware", ui.SCAN_LIMITS)
        process.complete(0, b"Scanned files: 8\n")
        self.assertIn("files scanned", self.window.status.text())
        self.assertIn("does not guarantee", self.window.status.text())
        self.assertIn("Scanned files: 8", self.window.log.toPlainText())

    def test_scan_threat_error_and_crash_are_distinct(self):
        for code, exit_status, expected in ((1, QProcess.NormalExit, "Threats detected"),
                                             (2, QProcess.NormalExit, "errors"),
                                             (0, QProcess.CrashExit, "errors")):
            with self.subTest(code=code, exit_status=exit_status):
                self.processes.clear()
                self.scan().complete(code, status=exit_status)
                self.assertIn(expected, self.window.status.text())

    def test_scan_stop_is_incomplete_and_close_waits(self):
        process = self.scan()
        event = QCloseEvent()
        self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.window.stop_scan()
        self.assertTrue(process.terminated)
        self.assertFalse(self.window.stop_button.isEnabled())
        process.complete(0)
        self.assertIn("Scan stopped", self.window.status.text())
        self.assertNotIn("No known threats", self.window.status.text())

    def test_definitions_use_fixed_helper_json_and_report_background_request_honestly(self):
        self.ready = False
        self.window.update_definitions()
        process = self.processes[-1]
        self.assertEqual(process.command, ("/usr/bin/pkexec", [ui.usb_backend.HELPER_PATH]))
        self.assertEqual(json.loads(process.stdin), {"action": "refresh-definitions", "stream": True})
        self.assertFalse(process.input_closed)
        process.complete(output=json.dumps({"ok": True, "updating": True,
            "message": "Virus definition update requested. Refresh after the download finishes."}).encode())
        self.wait_for(lambda: not self.window.busy)
        self.assertIn("requested", self.window.status.text())
        self.assertIn("missing", self.window.definitions_status.text())

    def test_definition_progress_is_live_bounded_and_cancel_uses_the_owned_job_control_channel(self):
        self.ready = False
        self.window.update_definitions()
        process = self.processes[-1]
        self.assertTrue(self.window.definitions_cancel_button.isEnabled())
        self.assertFalse(process.input_closed)
        process.stdout = b'{"event":"progress","message":"daily.cvd: '
        process.readyReadStandardOutput.emit()
        process.stdout = b'40%"}\n'
        process.readyReadStandardOutput.emit()
        self.assertIn('daily.cvd: 40%', self.window.log.toPlainText())
        self.assertIn('daily.cvd: 40%', self.window.status.text())
        self.assertEqual((self.window.progress.minimum(), self.window.progress.maximum()), (0, 0))
        event = QCloseEvent(); self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.window.cancel_definitions()
        lines = process.stdin.decode().splitlines()
        self.assertEqual(json.loads(lines[1]), {'action': 'cancel'})
        self.assertTrue(process.input_closed)
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)
        self.assertFalse(self.window.definitions_cancel_button.isEnabled())
        self.assertTrue(self.window.busy)
        process.complete(1, b'{"ok":false,"cancelled":true,"message":"cancelled"}\n')
        self.wait_for(lambda: not self.window.busy)
        self.assertIn('cancelled', self.window.status.text())
        self.assertFalse(self.window.scan_button.isEnabled())

    def test_streaming_definition_success_is_parsed_after_progress_records(self):
        self.window.update_definitions()
        process = self.processes[-1]
        process.complete(0, b'{"event":"progress","message":"Checking daily.cvd"}\n{"ok":true,"message":"Virus definitions are ready."}\n')
        self.wait_for(lambda: not self.window.busy)
        self.assertEqual(self.window.status.text(), 'Virus definitions are ready.')
        self.assertIn('Checking daily.cvd', self.window.log.toPlainText())

    def test_scan_modes_offer_an_explicit_archive_tradeoff(self):
        self.assertEqual(self.window.scan_mode.currentData(), 'quick')
        self.assertIn('skips archive contents', ui.SCAN_MODES)
        self.window.scan_mode.setCurrentIndex(1)
        self.assertEqual(self.window.scan_mode.currentData(), 'full')
        scanner = Mock(return_value=['clamscan', '--', self.mounted.mountpoint])
        self.window.scanner = scanner
        self.scan().complete(0)
        scanner.assert_called_once_with(self.mounted, mode='full')

    def format_dialog(self):
        dialog = Mock()
        dialog.exec_.return_value = QDialog.Accepted
        dialog.filesystem.currentText.return_value = "FAT32"
        dialog.request.return_value = dict(action="format", path=self.volume.path,
            fingerprint=self.volume.fingerprint, filesystem="vfat", label="TRAVEL")
        return dialog

    def test_format_requires_final_confirmation_and_cannot_be_cancelled_or_closed(self):
        dialog = self.format_dialog()
        with patch.object(ui, "FormatDialog", return_value=dialog), patch.object(ui.QMessageBox, "warning", return_value=QMessageBox.Yes) as confirm:
            self.window.format_selected()
        self.assertEqual(confirm.call_args.args[-1], QMessageBox.No)
        process = self.processes[-1]
        self.assertEqual(process.command, ("/usr/bin/pkexec", [ui.usb_backend.HELPER_PATH]))
        self.assertEqual(json.loads(process.stdin), dialog.request.return_value)
        self.assertFalse(self.window.stop_button.isEnabled())
        self.assertFalse(self.window.definitions_cancel_button.isEnabled())
        event = QCloseEvent()
        self.window.closeEvent(event)
        self.assertFalse(event.isAccepted())
        self.window.stop_scan()
        before = bytes(process.stdin)
        self.window.cancel_definitions()
        self.assertEqual(bytes(process.stdin), before)
        self.assertFalse(process.terminated)
        self.assertFalse(process.killed)
        process.complete(output=b'{"ok":true,"message":"USB volume formatted."}')
        self.wait_for(lambda: not self.window.busy)
        self.assertEqual(self.window.status.text(), "USB volume formatted.")

    def test_format_no_or_read_only_never_starts_helper(self):
        with patch.object(ui, "FormatDialog", return_value=self.format_dialog()), patch.object(ui.QMessageBox, "warning", return_value=QMessageBox.No):
            self.window.format_selected()
        self.assertEqual(self.processes, [])
        self.volumes = [replace(self.volume, read_only=True)]
        self.window.refresh_devices()
        self.wait_for(lambda: not self.window.busy)
        self.assertFalse(self.window.format_button.isEnabled())
        self.window.format_selected()
        self.assertEqual(self.processes, [])

    def test_failed_start_and_invalid_helper_response_release_window(self):
        self.window.update_definitions()
        self.processes[-1].errorOccurred.emit(QProcess.FailedToStart)
        self.assertFalse(self.window.busy)
        self.assertIn("could not start", self.window.status.text())
        for output in (b"unexpected", b"[]", b"42", b"null"):
            with self.subTest(output=output):
                self.window.update_definitions()
                self.processes[-1].complete(output=output)
                self.assertFalse(self.window.busy)
                self.assertIn("could not be updated", self.window.status.text())

    def test_scan_output_and_helper_buffers_are_bounded(self):
        process = self.scan()
        process.stdout = b"x" * 1000000
        process.readyReadStandardOutput.emit()
        self.assertLessEqual(len(self.window.log.toPlainText()), 65536)
        process.complete(0)
        self.window.update_definitions()
        process = self.processes[-1]
        process.stdout = b"x" * 1000000
        process.readyReadStandardOutput.emit()
        self.assertEqual(len(self.window._pending), 16384)
        process.complete(1)

    def test_format_dialog_exact_name_acknowledgement_and_safe_filesystems(self):
        dialog = ui.FormatDialog(self.volume)
        ok = dialog.buttons.button(QDialogButtonBox.Ok)
        self.assertFalse(ok.isEnabled())
        self.assertEqual([dialog.filesystem.itemData(i) for i in range(dialog.filesystem.count())], ["vfat", "exfat"])
        self.assertEqual([dialog.method.itemData(i) for i in range(dialog.method.count())], ['quick', 'full'])
        self.assertEqual(dialog.request()['method'], 'quick')
        dialog.method.setCurrentIndex(1)
        self.assertEqual(dialog.request()['method'], 'full')
        dialog.device_name.setText("sdb1")
        self.assertFalse(ok.isEnabled())
        dialog.acknowledge.setChecked(True)
        self.assertTrue(ok.isEnabled())
        dialog.label.setText("bad/label")
        self.assertFalse(ok.isEnabled())
        dialog.label.setText("TRAVEL")
        self.assertTrue(ok.isEnabled())
        dialog.device_name.setText("/dev/sdb1")
        self.assertFalse(ok.isEnabled())
        dialog.deleteLater()


if __name__ == "__main__":
    unittest.main()
