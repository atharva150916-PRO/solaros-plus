"""Account UI regressions; only fixture helpers and temporary avatars are used."""
import importlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))

from PyQt5.QtCore import QEventLoop, QObject, QTimer, pyqtSignal
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtWidgets import QApplication, QDialog, QLineEdit

ui = importlib.import_module("originos.accounts_ui")


class FakeClient(QObject):
    request_finished = pyqtSignal(str, object)

    def __init__(self):
        super().__init__()
        self.requests = []

    def request(self, action, **fields):
        self.requests.append((action, fields))
        return True

    def reply(self, action, **fields):
        self.request_finished.emit(action, fields)


class AccountUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_all_authentication_fields_mask_and_clear_secrets(self):
        proof = ui.ProofFields()
        self.assertEqual(proof.secret.echoMode(), QLineEdit.Password)
        self.assertTrue(all(answer.echoMode() == QLineEdit.Password for answer in proof.answers))
        proof.secret.setText("fixture-password")
        self.assertEqual(proof.take_proof(), {"method": "password", "secret": "fixture-password"})
        self.assertEqual(proof.secret.text(), "")
        proof.method.setCurrentIndex(proof.method.findData("questions"))
        for answer in proof.answers:
            answer.setText("fixture answer")
        self.assertEqual(proof.take_proof()["answers"], ["fixture answer"] * 3)
        self.assertTrue(all(not answer.text() for answer in proof.answers))

    def test_avatar_is_cropped_rasterized_and_saved_as_png(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.bmp"
            image = QImage(120, 80, QImage.Format_RGB32)
            image.fill(QColor("red"))
            self.assertTrue(image.save(str(source), "BMP"))
            destination = ui.save_profile_picture(source, root)
            saved = QImage(str(destination))
            self.assertEqual((saved.width(), saved.height()), (512, 512))
            self.assertTrue(destination.read_bytes().startswith(b"\x89PNG"))
            self.assertEqual(destination.stat().st_mode & 0o777, 0o644)
            self.assertFalse(list(root.glob(".face-*")))

    def test_avatar_refuses_svg_symlinks_and_oversized_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "input.svg"
            source.write_text('<svg xmlns="http://www.w3.org/2000/svg"><image href="file:///etc/passwd"/></svg>')
            with self.assertRaises(ValueError):
                ui.save_profile_picture(source, root)
            target = root / "important"
            target.write_text("keep me")
            (root / ".face").symlink_to(target)
            with self.assertRaises(ValueError):
                ui.save_profile_picture(source, root)
            self.assertEqual(target.read_text(), "keep me")
            (root / ".face").unlink()
            source.write_bytes(b"x" * (ui.MAX_AVATAR_BYTES + 1))
            with self.assertRaises(ValueError):
                ui.save_profile_picture(source, root)
            self.assertFalse((root / ".face").exists())

    def test_explicit_optout_cancel_does_not_send_or_consume_proof(self):
        client = FakeClient()
        dialog = ui.RecoveryEnrollmentDialog("alice", client=client)
        dialog.method.setCurrentIndex(dialog.method.findData("none"))
        dialog.proof.secret.setText("fixture-password")
        with patch.object(ui, "confirm_no_recovery", return_value=False):
            dialog._save()
        self.assertEqual(client.requests, [])
        self.assertEqual(dialog.proof.secret.text(), "fixture-password")
        with patch.object(ui, "confirm_no_recovery", return_value=True):
            dialog._save()
        self.assertEqual(client.requests[-1], ("opt_out", {
            "username": "alice", "auth": {"method": "password", "secret": "fixture-password"}, "confirmed": True}))
        self.assertFalse(dialog.proof.secret.text())
        client.reply("opt_out", ok=True)
        self.assertTrue(dialog.recovery_complete)
        self.assertEqual(dialog.result(), QDialog.Accepted)

    def test_bootstrap_is_only_offered_when_backend_exposes_it(self):
        normal = ui.RecoveryEnrollmentDialog("alice", client=FakeClient(), status={"enrollment_pending": True})
        self.assertEqual(normal.proof.method.findData("bootstrap"), -1)
        emergency = ui.RecoveryEnrollmentDialog("alice", client=FakeClient(), status={"bootstrap_available": True})
        self.assertEqual(emergency.proof.take_proof(), {"method": "bootstrap"})

    def test_question_setup_requires_distinct_questions_and_clears_answers(self):
        client = FakeClient()
        dialog = ui.RecoveryEnrollmentDialog("alice", client=client)
        dialog.method.setCurrentIndex(dialog.method.findData("questions"))
        for field in dialog.questions:
            field.setText("Duplicate question?")
        for field in dialog.answers:
            field.setText("fixture answer")
        dialog.proof.secret.setText("fixture-password")
        dialog._save()
        self.assertEqual(client.requests, [])
        for number, field in enumerate(dialog.questions):
            field.setText("Unique question %d?" % number)
        dialog._save()
        self.assertEqual(client.requests[-1][0], "setup_questions")
        self.assertEqual(len(client.requests[-1][1]["questions"]), 3)
        self.assertTrue(all(not answer.text() for answer in dialog.answers))

    def test_key_response_is_consumed_instead_of_retained_by_dialog(self):
        dialog = ui.RecoveryEnrollmentDialog("alice", client=FakeClient())
        result = {"ok": True, "recovery_key": "fixture-key-only"}
        with patch.object(QDialog, "exec_", return_value=QDialog.Accepted):
            dialog._success("setup_key", result)
        self.assertNotIn("recovery_key", result)
        self.assertTrue(dialog.recovery_complete)

    def test_recovery_requires_proof_and_matching_password_and_clears_on_failure(self):
        client = FakeClient()
        dialog = ui.RecoveryWindow("alice", client=client, auto_refresh=False)
        dialog.password.setText("fixture-new-password")
        dialog.repeat.setText("different")
        dialog._reset()
        self.assertEqual(client.requests, [])
        dialog.repeat.setText(dialog.password.text())
        dialog.proof.secret.setText("fixture-recovery-key")
        dialog._reset()
        self.assertEqual(client.requests[-1][0], "reset_password")
        self.assertEqual(client.requests[-1][1]["auth"], {"method": "key", "secret": "fixture-recovery-key"})
        self.assertFalse(dialog.password.text())
        self.assertFalse(dialog.repeat.text())
        self.assertFalse(dialog.proof.secret.text())
        client.reply("reset_password", ok=False, error="Recovery proof was not accepted. Try again later.")
        self.assertFalse(dialog.password_reset)
        self.assertIn("Try again later", dialog.status.text())

    def test_legacy_login_is_only_offered_for_eligible_status_and_signals_after_success(self):
        client = FakeClient()
        dialog = ui.RecoveryWindow("alice", client=client, auto_refresh=False)
        granted = []
        dialog.loginGrantRequested.connect(granted.append)
        dialog.refresh()
        client.reply("status", ok=True, legacy_skip_available=False)
        self.assertFalse(dialog.skip.isEnabled())
        dialog.refresh()
        client.reply("status", ok=True, legacy_skip_available=True)
        self.assertTrue(dialog.skip.isEnabled())
        # A successful helper grant alone authorizes the greeter action. The
        # UI does not start a shell, call login or create a fake desktop session.
        dialog._target = "alice"
        dialog._waiting = "issue_legacy_skip"
        client.reply("issue_legacy_skip", ok=True, grant_valid_for_seconds=60)
        self.assertEqual(granted, ["alice"])
        self.assertTrue(dialog.grant_requested)
        self.assertEqual(dialog.recovered_username, "alice")

    def test_account_list_controls_add_permission(self):
        client = FakeClient()
        with patch.object(ui, "current_username", return_value="alice"):
            panel = ui.AccountsPanel(client=client, auto_refresh=False)
        panel.refresh()
        client.reply("list_users", ok=True, users=[
            {"username": "alice", "display_name": "Alice", "administrator": False},
            {"username": "bob", "display_name": "Bob", "administrator": True}])
        self.assertEqual(panel.users.count(), 2)
        self.assertFalse(panel.add_button.isEnabled())
        self.assertEqual(client.requests[-1], ("status", {"username": "alice"}))

    def test_power_gate_allows_configured_or_optout_and_cancel_keeps_state(self):
        for state in ({"configured": True}, {"opted_out": True}):
            client = FakeClient()
            QTimer.singleShot(5, lambda client=client, state=state: client.reply("status", ok=True, **state))
            self.assertTrue(ui.ensure_recovery_before_poweroff(client=client))
            self.assertEqual([request[0] for request in client.requests], ["status"])
        client = FakeClient()
        QTimer.singleShot(5, lambda: client.reply("status", ok=True))
        with patch.object(ui.RecoveryEnrollmentDialog, "exec_", return_value=QDialog.Rejected):
            self.assertFalse(ui.ensure_recovery_before_poweroff(client=client))
        self.assertEqual([request[0] for request in client.requests], ["status"])

    def test_qprocess_uses_json_stdin_keeps_event_loop_live_and_clears_buffers(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / "helper.py"
            helper.write_text("import json,sys,time\nrequest=json.load(sys.stdin)\ntime.sleep(.1)\n"
                              "print(json.dumps({'ok':True,'argv':sys.argv,'action':request['action'],'received':request['auth']['secret']}))\n")
            client = ui.AccountClient(helper=str(helper), pkexec=sys.executable)
            replies, pulses = [], []
            loop = QEventLoop()
            client.request_finished.connect(lambda action, result: (replies.append((action, result)), loop.quit()))
            self.assertTrue(client.request("setup_key", username="alice", auth={"method": "password", "secret": "fixture-secret"}))
            self.assertFalse(client.request("status", username="alice"))
            QTimer.singleShot(20, lambda: pulses.append(True))
            QTimer.singleShot(3000, loop.quit)
            loop.exec_()
            self.assertTrue(pulses)
            self.assertEqual(replies[0][1]["argv"], [str(helper)])
            self.assertEqual(replies[0][1]["received"], "fixture-secret")
            self.assertIsNone(client.process)
            self.assertFalse(client._input)
            self.assertFalse(client._output)

    def test_greeter_nologin_shell_is_omitted_only_from_fixed_helper_child(self):
        with tempfile.TemporaryDirectory() as directory:
            helper = Path(directory) / "helper.py"
            helper.write_text("import json,os,sys\n"
                              "if os.environ.get('SHELL') in ('/bin/false','/usr/sbin/nologin'): sys.exit(127)\n"
                              "request=json.load(sys.stdin)\n"
                              "print(json.dumps({'ok':True,'has_shell':'SHELL' in os.environ,'display':os.environ.get('DISPLAY'),'action':request['action']}))\n")
            for cls, action in ((ui.AccountClient, 'get_questions'), (ui.ProfileClient, 'set')):
                with self.subTest(client=cls.__name__), patch.dict(os.environ, {'SHELL':'/usr/sbin/nologin','DISPLAY':':99'}):
                    client = cls(helper=str(helper), pkexec=sys.executable)
                    replies = []
                    loop = QEventLoop()
                    client.request_finished.connect(lambda action, result: (replies.append(result), loop.quit()))
                    self.assertTrue(client.request(action, username='alice'))
                    QTimer.singleShot(3000, loop.quit)
                    loop.exec_()
                    self.assertTrue(replies)
                    self.assertTrue(replies[0]['ok'])
                    self.assertFalse(replies[0]['has_shell'])
                    self.assertEqual(replies[0]['display'], ':99')
                    self.assertEqual(os.environ['SHELL'], '/usr/sbin/nologin')

    def test_pkexec_unauthorized_is_not_misreported_as_user_cancellation(self):
        for code, expected in ((126, 'cancelled'), (127, 'authorization_failed')):
            with self.subTest(exit_code=code), tempfile.TemporaryDirectory() as directory:
                helper = Path(directory) / 'exit.py'
                helper.write_text('import sys\nsys.exit(%d)\n' % code)
                client = ui.AccountClient(helper=str(helper), pkexec=sys.executable)
                replies = []
                loop = QEventLoop()
                client.request_finished.connect(lambda action, result: (replies.append(result), loop.quit()))
                client.request('status', username='alice')
                QTimer.singleShot(3000, loop.quit)
                loop.exec_()
                self.assertEqual(replies[0]['code'], expected)
                if code == 127:
                    self.assertNotIn('cancelled', replies[0]['error'].lower())


if __name__ == "__main__":
    unittest.main()
