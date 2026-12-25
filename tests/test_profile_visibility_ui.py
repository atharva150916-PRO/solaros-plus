"""Visible account controls and sanitized photo handoff; no host account edits."""
import base64
import importlib
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace, ModuleType
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'rootfs/usr/lib/originos'))
from PyQt5.QtCore import QObject, pyqtSignal
from PyQt5.QtGui import QColor, QImage
from PyQt5.QtWidgets import QApplication, QDialog, QScrollArea
from originos import accounts_ui as ui, greeter


class Client(QObject):
    request_finished = pyqtSignal(str, object)
    def __init__(self):
        super().__init__(); self.requests = []
    def request(self, action, **fields):
        self.requests.append((action, fields)); return True
    def reply(self, action, **fields):
        self.request_finished.emit(action, fields)


class ProfileUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_missing_picture_has_visible_default_and_add_account_is_outside_scroll(self):
        with tempfile.TemporaryDirectory() as temp:
            portrait = ui.profile_pixmap(96, home=temp)
            self.assertFalse(portrait.isNull())
            self.assertGreater(portrait.toImage().pixelColor(48, 48).alpha(), 0)
        panel = ui.AccountsPanel(client=Client(), profile_client=Client(), auto_refresh=False)
        panel.resize(460, 300); panel.show(); self.app.processEvents()
        self.assertFalse(panel.avatar.pixmap().isNull())
        parent = panel.add_button.parentWidget()
        while parent is not None:
            self.assertNotIsInstance(parent, QScrollArea)
            parent = parent.parentWidget()
        self.assertTrue(panel.add_button.isVisible())
        self.assertLessEqual(panel.add_button.geometry().bottom(), panel.height())
        panel.close()

    def test_photo_sync_uses_fixed_helper_json_and_reports_partial_failure(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp); source = home/'photo.bmp'
            image = QImage(120, 80, QImage.Format_RGB32); image.fill(QColor('blue')); image.save(str(source), 'BMP')
            client = Client()
            person = SimpleNamespace(pw_dir=temp, pw_name='alex')
            with patch.object(ui.pwd, 'getpwuid', return_value=person):
                panel = ui.AccountsPanel(client=Client(), profile_client=client, auto_refresh=False)
                changes = []; panel.photo_changed.connect(lambda: changes.append(True))
                with patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(str(source), '')):
                    panel._picture()
                action, fields = client.requests[-1]
                self.assertEqual(action, 'set'); self.assertEqual(set(fields), {'png'})
                self.assertEqual(base64.b64decode(fields['png']), (home/'.face').read_bytes())
                self.assertEqual(len(changes), 1)
                self.assertFalse(panel.picture_button.isEnabled())
                client.reply('set', ok=False, error='fixture denied')
                self.assertIn('Desktop picture saved, but', panel.status.text())
                self.assertTrue(panel.picture_button.isEnabled())
                client.reply('set', ok=True)
                self.assertIn('desktop and next sign-in', panel.status.text())
                with patch.object(ui.QFileDialog, 'getOpenFileName', return_value=(str(source), '')), patch.object(client, 'request', side_effect=ValueError('Fixture request failed.')):
                    panel._picture()
                self.assertTrue(panel.picture_button.isEnabled())
                self.assertIn('Fixture request failed', panel.status.text())
                panel.close()
        self.assertEqual(ui.PROFILE_HELPER, '/usr/lib/solaros-plus/solaros-profile-helper')
        self.assertEqual(ui.ProfileClient.allowed_actions, frozenset(('set',)))

    def test_new_account_collects_profile_and_recovery_before_privileged_create(self):
        client = Client(); dialog = ui.AddAccountDialog(client=client)
        dialog.username.setText('newuser'); dialog.display_name.setText('New User')
        dialog.password.setText('fixture-password'); dialog.repeat.setText('fixture-password')
        dialog.admin_password.setText('fixture-admin')
        dialog._save(); self.assertFalse(client.requests)
        dialog.recovery.method.setCurrentIndex(dialog.recovery.method.findData('key'))
        dialog.recovery.generate_key(); dialog.recovery.saved.setChecked(True)
        dialog.portrait.avatar = base64.b64encode(b'fixture-normalized-png').decode()
        dialog._save()
        action, fields = client.requests[-1]
        self.assertEqual(action, 'add_user')
        self.assertEqual(fields['new_username'], 'newuser')
        self.assertEqual(fields['profile_png'], dialog.portrait.avatar)
        self.assertEqual(fields['recovery']['key']['algorithm'], 'scrypt-16384-8-1')
        self.assertFalse(fields['recovery']['opted_out'])
        self.assertFalse(dialog.password.text()); self.assertFalse(dialog.admin_password.text())
        self.assertFalse(dialog.recovery.key_label.text())
        client.reply('add_user', ok=True, username='newuser', uid=1001)
        self.assertEqual(dialog.result(), QDialog.Accepted)

    def test_dense_picture_is_reduced_to_the_privileged_png_contract(self):
        from originos.profile_backend import validate_png
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            image = QImage(os.urandom(512*512*4), 512, 512, QImage.Format_RGBA8888).copy()
            source = root/'dense.png'; self.assertTrue(image.save(str(source), 'PNG'))
            path = ui.save_profile_picture(source, root)
            data = path.read_bytes()
            self.assertLessEqual(len(data), 393216)
            self.assertTrue(validate_png(data).startswith(b'\x89PNG'))

    def test_new_account_decline_requires_confirmation(self):
        client = Client(); dialog = ui.AddAccountDialog(client=client)
        dialog.password.setText('fixture-password'); dialog.repeat.setText('fixture-password')
        dialog.admin_password.setText('fixture-admin')
        dialog.recovery.method.setCurrentIndex(dialog.recovery.method.findData('none'))
        with patch.object(ui, 'confirm_no_recovery', return_value=False): dialog._save()
        self.assertFalse(client.requests)
        with patch.object(ui, 'confirm_no_recovery', return_value=True): dialog._save()
        self.assertTrue(client.requests[-1][1]['recovery']['opted_out'])

    def test_greeter_prefers_cache_over_home_hint_and_refuses_symlink_or_svg(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp); cached = root/'1000-alex.png'
            image = QImage(32, 32, QImage.Format_RGBA8888); image.fill(QColor('red')); image.save(str(cached), 'PNG')
            module = ModuleType('originos.profile_backend'); module.cached_profile_path = lambda username: cached
            with patch.dict(sys.modules, {'originos.profile_backend': module}):
                data, kind = greeter.profile_picture_data('alex', '/not-readable/home/.face')
                self.assertEqual(data, cached.read_bytes()); self.assertEqual(kind, 'png')
                person = SimpleNamespace(pw_dir=str(root/'private-home'), pw_name='alex')
                with patch.object(ui.pwd, 'getpwuid', return_value=person):
                    self.assertFalse(ui.profile_pixmap().isNull())
            module.cached_profile_path = lambda username: None
            linked = root/'link.png'; linked.symlink_to(cached)
            svg = root/'image.svg'; svg.write_text('<svg/>')
            with patch.dict(sys.modules, {'originos.profile_backend': module}):
                self.assertIsNone(greeter.profile_picture_data('alex', str(linked)))
                self.assertIsNone(greeter.profile_picture_data('alex', str(svg)))
                self.assertIsNone(greeter.profile_picture_data('../root', str(cached)))

    def test_greeter_checks_raster_dimensions_before_decode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            module = ModuleType('originos.profile_backend'); module.cached_profile_path = lambda username: None
            image = QImage(32, 24, QImage.Format_RGB32); image.fill(QColor('blue'))
            with patch.dict(sys.modules, {'originos.profile_backend': module}):
                for extension, kind in (('png','png'), ('jpg','jpeg'), ('bmp','bmp')):
                    source = root/('photo.'+extension); self.assertTrue(image.save(str(source)))
                    data, actual = greeter.profile_picture_data('alex', str(source))
                    self.assertEqual(actual, kind)
                    self.assertEqual(greeter.raster_dimensions(data, kind), (32,24))
                png = root/'huge.png'; data = bytearray((root/'photo.png').read_bytes())
                data[16:20] = (1000000000).to_bytes(4,'big'); png.write_bytes(data)
                self.assertIsNone(greeter.profile_picture_data('alex', str(png)))

    def test_desktop_has_visible_photo_button_and_refreshes_after_photo_change(self):
        from originos import desktop
        with tempfile.TemporaryDirectory() as temp:
            person = SimpleNamespace(pw_dir=temp, pw_name='alex', pw_uid=os.getuid())
            calls = []
            with patch.object(desktop.pwd, 'getpwuid', return_value=person), patch.object(desktop, 'load_preferences', return_value={'display_name':'Alex'}):
                window = desktop.DesktopWindow({'accounts':lambda: calls.append('accounts')})
                self.assertFalse(window.profile_button.icon().isNull())
                self.assertIn('Alex', window.profile_button.text())
                window.profile_button.click(); self.assertEqual(calls, ['accounts'])
                before = window._profile_stamp
                image = QImage(32, 32, QImage.Format_RGB32); image.fill(QColor('green')); image.save(str(Path(temp)/'.face'), 'PNG')
                window.refresh_profile_picture()
                self.assertNotEqual(before, window._profile_stamp)
                window.timer.stop(); window.close()


if __name__ == '__main__': unittest.main()
