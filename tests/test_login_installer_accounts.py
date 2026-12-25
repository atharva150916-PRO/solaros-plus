"""Login conversations and installer jobs use fakes and temporary roots only."""
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'rootfs/usr/lib/originos'))
from originos import greeter, installer_accounts as accounts, login_integration as integration
from originos.accounts_backend import hash_secret, normalize_key, verify_secret

HASH = '$6$0123456789abcdef$' + 'a' * 86


def primary():
    return {'key': None, 'questions': [], 'opted_out': True, 'avatar': None}


def extra():
    return dict(primary(), username='alex', display_name='Alex Example', password_hash=HASH, administrator=False)


class FakeGreeter:
    def __init__(self):
        self.signals = {}; self.calls = []; self.active = False; self.authenticated = False; self.user = 'alice'
    def connect(self, signal, callback): self.signals[signal] = callback
    def get_in_authentication(self): return self.active
    def authenticate(self, user): self.calls.append(('authenticate', user)); self.active = True
    def cancel_authentication(self): self.calls.append(('cancel',))
    def respond(self, value): self.calls.append(('respond', value))
    def get_is_authenticated(self): return self.authenticated
    def get_authentication_user(self): return self.user
    def start_session_sync(self, value): self.calls.append(('session', value)); return True


class LoginTests(unittest.TestCase):
    def setUp(self):
        self.backend = FakeGreeter(); self.view = mock.Mock()
        self.controller = greeter.LoginController(self.backend, self.view)

    def test_normal_password_crosses_lightdm_conversation_only(self):
        self.controller.login('alice', 'secret password')
        self.assertEqual(self.backend.calls, [('authenticate', 'alice')])
        self.controller.prompt(self.backend, 'Password:', 1)
        self.assertEqual(self.backend.calls[-1], ('respond', 'secret password'))
        self.assertIsNone(self.controller.pending_password)
        self.backend.authenticated = True
        self.controller.complete(self.backend)
        self.assertEqual(self.backend.calls[-1], ('session', 'originos'))

    def test_failed_or_mismatched_auth_never_starts_session(self):
        for authenticated, user in [(False, 'alice'), (True, 'other')]:
            self.backend.authenticated, self.backend.user = authenticated, user
            self.controller.username = 'alice'
            self.controller.complete(self.backend)
        self.assertFalse(any(call[0] == 'session' for call in self.backend.calls))

    def test_user_switch_waits_for_cancel_before_new_auth(self):
        self.backend.active = True
        self.controller.login('alice', 'secret')
        self.assertEqual(self.backend.calls, [('cancel',)])
        self.controller.prompt(self.backend, 'Old account password:', 1)
        self.assertEqual(self.backend.calls, [('cancel',)])
        self.controller.complete(self.backend)
        self.assertEqual(self.backend.calls[-1], ('authenticate', 'alice'))

    def test_additional_pam_prompts_are_answered_explicitly(self):
        self.controller.login('alice', 'first')
        self.controller.prompt(self.backend, 'Password:', 1)
        self.controller.prompt(self.backend, 'Verification code:', 0)
        self.assertTrue(self.controller.waiting_prompt)
        self.view.prompt.assert_called_with('Verification code:', False)
        self.controller.answer('answer')
        self.assertEqual(self.backend.calls[-1], ('respond', 'answer'))

    def test_recovery_result_bounded_and_bound_to_requested_account(self):
        self.assertEqual(greeter.recovery_result('{"action":"legacy-skip","username":"alice"}', 'alice'), 'legacy-skip')
        self.assertEqual(greeter.recovery_result('{"action":"password-reset","username":"alice"}', 'alice'), 'password-reset')
        for output in ['', 'no json', '[]', '{"action":"legacy-skip","username":"root"}', 'x'*9000]:
            self.assertIsNone(greeter.recovery_result(output, 'alice'))

    def test_existing_dotted_username_can_sign_in(self):
        self.controller.login('old.user', 'existing password')
        self.assertEqual(self.backend.calls, [('authenticate', 'old.user')])

    def test_invalid_username_cannot_authenticate(self):
        for name in ['root; touch /tmp/unsafe', '../alice', '-x', '']:
            self.controller.login(name)
        self.assertEqual(self.backend.calls, [])


class OfflineIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def write(self, relative, value):
        path = self.root / relative; path.parent.mkdir(parents=True, exist_ok=True); path.write_text(value)
        return path

    def test_only_lightdm_pam_is_changed_and_second_apply_is_identical(self):
        content = '#%PAM-1.0\nauth requisite pam_nologin.so\n@include common-auth\n@include common-account\n'
        path = self.write('etc/pam.d/lightdm', content)
        other = self.write('etc/pam.d/sshd', content)
        integration.configure_lightdm(self.root)
        updated = path.read_text()
        self.assertLess(updated.index(integration.PAM_LINE), updated.index('@include common-auth'))
        self.assertIn('pam_nologin.so', updated)
        self.assertEqual(other.read_text(), content)
        integration.configure_lightdm(self.root)
        self.assertEqual(path.read_text(), updated)
        self.assertEqual(updated.count(integration.PAM_LINE), 1)
        self.assertEqual((self.root/'etc/lightdm/lightdm.conf.d/35-solaros-accounts.conf').read_text(), '[Seat:*]\ngreeter-session=solaros-greeter\n')

    def test_preserve_administrator_greeter_and_unusual_pam_stack(self):
        pam = self.write('etc/pam.d/lightdm', 'auth required administrator_module.so\n')
        self.write('etc/lightdm/lightdm.conf.d/99-custom.conf', '[Seat:*]\ngreeter-session=other-greeter\n')
        integration.configure_lightdm(self.root)
        self.assertEqual(pam.read_text(), 'auth required administrator_module.so\n')
        self.assertFalse((self.root/'etc/lightdm/lightdm.conf.d/35-solaros-accounts.conf').exists())

    def test_calamares_module_after_users_before_umount_and_preserves_values(self):
        import yaml
        original = {'modules-search':['local','/custom/modules'], 'dont-chroot': False,
                    'branding':'custom', 'custom-setting': {'preserve':[1,2]},
                    'sequence':[{'show':['welcome','users','summary']}, {'exec':['partition','mount','unpackfs','users','bootloader','umount']}]}
        path = self.write('etc/calamares/settings.conf', yaml.safe_dump(original))
        self.assertTrue(integration.configure_calamares(self.root))
        updated = yaml.safe_load(path.read_text()); jobs=updated['sequence'][1]['exec']
        self.assertEqual(jobs, ['partition','mount','unpackfs','users','solarosaccounts','solaroslogin','bootloader','umount'])
        self.assertEqual(updated['custom-setting'], original['custom-setting'])
        self.assertEqual(updated['branding'], 'custom')
        before=path.read_text(); integration.configure_calamares(self.root)
        self.assertEqual(path.read_text(), before)
        self.assertIn('/custom/modules', updated['modules-search'])

    def test_ambiguous_or_non_target_installer_rejected_without_write(self):
        for config in ['dont-chroot: true\nsequence: [{exec: [users]}]\n', 'sequence: [{exec: [partition, umount]}]\n']:
            path=self.write('etc/calamares/settings.conf', config)
            with self.assertRaises(ValueError): integration.configure_calamares(self.root)
            self.assertEqual(path.read_text(), config)

    def test_extra_names_forbidden_before_primary_user_page_and_restored(self):
        import yaml
        self.write('etc/calamares/settings.conf', 'sequence: [{exec: [users]}]\n')
        source='user:\n  shell: /bin/bash\n  forbidden_names: [root, special]\ndoAutologin: false\n'
        path=self.write('etc/calamares/modules/users.conf', source)
        originals=integration.reserve_installer_usernames(self.root,['alex','sam'])
        config=yaml.safe_load(path.read_text())
        self.assertEqual(config['user']['forbidden_names'], ['root','special','alex','sam'])
        self.assertFalse(config['doAutologin'])
        integration.restore_installer_usernames(originals)
        self.assertEqual(path.read_text(),source)


class PlanValidationTests(unittest.TestCase):
    def test_valid_opt_out_key_and_questions_plans(self):
        plan={'schema':1,'primary':primary(),'additional':[extra()]}
        accounts.validate_plan(plan)
        key=hash_secret(normalize_key('ABCD-EFGH-IJKL-MNOP'))
        plan['primary'].update(key=key,opted_out=False)
        accounts.validate_plan(plan)
        self.assertTrue(verify_secret(normalize_key('abcd efgh ijkl mnop'), key))
        plan['primary'].update(key=None,questions=[{'question':'A private question '+str(i),'answer':hash_secret('answer '+str(i))} for i in range(3)])
        accounts.validate_plan(plan)

    def test_rejects_plaintext_ambiguous_or_bad_account_fields(self):
        baseline={'schema':1,'primary':primary(),'additional':[extra()]}
        invalid=[]
        value=deepcopy(baseline); value['additional'][0]['password_hash']='plaintext-password';invalid.append(value)
        value=deepcopy(baseline); value['additional'][0]['username']='../root';invalid.append(value)
        value=deepcopy(baseline); value['primary']['opted_out']=False;invalid.append(value)
        value=deepcopy(baseline); value['additional'].append(extra());invalid.append(value)
        value=deepcopy(baseline); value['additional'][0]['display_name']='Name:root';invalid.append(value)
        value=deepcopy(baseline); value['primary']['key']={'secret':'plaintext'};invalid.append(value)
        value=deepcopy(baseline); value['primary']['avatar']=base64.b64encode(b'<svg>unsafe</svg>').decode();invalid.append(value)
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):accounts.validate_plan(value)

    def test_password_hash_uses_stdin_and_not_argv(self):
        result=types.SimpleNamespace(returncode=0,stdout=HASH+'\n')
        with mock.patch.object(accounts.subprocess,'run',return_value=result) as run:
            self.assertEqual(accounts.password_hash('my password'),HASH)
        self.assertNotIn('my password',repr(run.call_args.args))
        self.assertEqual(run.call_args.kwargs['input'],'my password\n')


class TargetJobTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'target';self.root.mkdir()
        for name in ['etc','usr/lib/solaros-plus','home/alice','var']:(self.root/name).mkdir(parents=True)
        (self.root/'etc/passwd').write_text('root:x:0:0:root:/root:/bin/bash\nalice:x:1000:1000:Alice:/home/alice:/bin/bash\n')
        (self.root/'etc/group').write_text('sudo:x:27:alice\naudio:x:29:alice\n')
        (self.root/'usr/lib/solaros-plus/solaros-accounts-helper').write_text('fixture helper')
        self.plan={'schema':1,'primary':primary(),'additional':[extra()]}
        self.plan_path=Path(self.temp.name)/'plan.json';self.plan_path.write_text('{}')
        self.commands=[]

    def run_fake(self,command,*,input=None):
        self.commands.append((command,input))
        if command[0]=='/usr/sbin/useradd':
            self.assertIn('--root',command);self.assertEqual(command[command.index('--root')+1],str(self.root))
            with (self.root/'etc/passwd').open('a') as stream:stream.write('alex:x:1001:1001:Alex:/home/alex:/bin/bash\n')
            (self.root/'home/alex').mkdir()
        return types.SimpleNamespace(returncode=0,stdout='{"ok":true}')

    def test_target_accounts_and_hashed_recovery_stay_inside_exact_target(self):
        with mock.patch.object(accounts.os,'geteuid',return_value=0), mock.patch.object(accounts.os.path,'ismount',return_value=True), \
             mock.patch.object(accounts,'read_plan',return_value=self.plan),mock.patch.object(accounts,'_run',side_effect=self.run_fake):
            self.assertEqual(accounts.apply_plan(str(self.root),'alice',self.plan_path),2)
        command,password=self.commands[1]
        self.assertEqual(command,['/usr/sbin/chpasswd','--root',str(self.root),'--encrypted'])
        self.assertEqual(password,'alex:'+HASH+'\n')
        command,records=self.commands[-1]
        self.assertEqual(command,['/usr/sbin/chroot',str(self.root),'/usr/lib/solaros-plus/solaros-accounts-helper','--initialize-install'])
        records=json.loads(records)['accounts'];self.assertEqual([a['username'] for a in records],['alice','alex'])
        self.assertNotIn('password_hash',records[1]);self.assertNotIn('avatar',records[0])
        self.assertFalse(self.plan_path.exists())

    def test_host_root_unmounted_symlink_and_nonhuman_accounts_rejected(self):
        with self.assertRaises(ValueError):accounts.target_root('/')
        with mock.patch.object(accounts.os.path,'ismount',return_value=False):
            with self.assertRaises(ValueError):accounts.target_root(str(self.root))
        linked=Path(self.temp.name)/'alias';linked.symlink_to(self.root)
        with mock.patch.object(accounts.os.path,'ismount',return_value=True):
            with self.assertRaises(ValueError):accounts.target_root(str(linked))
        with self.assertRaises(ValueError):accounts._target_user(self.root,'root')

    def test_collision_aborts_before_any_account_command(self):
        self.plan['additional'][0]['username']='alice'
        with mock.patch.object(accounts.os,'geteuid',return_value=0), mock.patch.object(accounts.os.path,'ismount',return_value=True), \
             mock.patch.object(accounts,'read_plan',return_value=self.plan),mock.patch.object(accounts,'_run') as run:
            with self.assertRaises(ValueError):accounts.apply_plan(str(self.root),'alice',self.plan_path)
        run.assert_not_called()

    def test_direct_calamares_without_plan_never_enables_legacy_skip(self):
        self.plan_path.unlink()
        with mock.patch.object(accounts.os,'geteuid',return_value=0), mock.patch.object(accounts.os.path,'ismount',return_value=True), \
             mock.patch.object(accounts,'_run',side_effect=self.run_fake):
            self.assertEqual(accounts.apply_plan(str(self.root),'alice',self.plan_path),1)
        self.assertEqual(len(self.commands),1)
        record=json.loads(self.commands[0][1])['accounts'][0]
        self.assertEqual(record,{'username':'alice','key':None,'questions':[],'opted_out':False})


class InstallerQtTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app=QApplication.instance() or QApplication([])

    def test_generate_recovery_key_stores_hash_and_requires_saved_confirmation(self):
        from originos.installer_accounts_ui import RecoveryChoices
        widget=RecoveryChoices();self.addCleanup(widget.close)
        widget.method.setCurrentIndex(1)
        with self.assertRaises(ValueError):widget.value()
        widget.generate_key()
        key=widget.key_label.text()
        self.assertGreaterEqual(len(key.replace('-','')),52)
        with self.assertRaises(ValueError):widget.value()
        widget.saved.setChecked(True);value=widget.value()
        self.assertTrue(verify_secret(normalize_key(key),value['key']))
        self.assertNotIn(key,json.dumps(value))
        widget.clear_secrets();self.assertEqual(widget.key_label.text(),'')

    def test_cancel_additional_account_clears_plaintext_and_has_scroll(self):
        from PyQt5.QtWidgets import QScrollArea
        from originos.installer_accounts_ui import AdditionalAccountDialog
        dialog=AdditionalAccountDialog();self.addCleanup(dialog.close)
        dialog.password.setText('secret password');dialog.confirm.setText('secret password')
        dialog.recovery.answers[0].setText('private answer')
        dialog.recovery.generate_key()
        self.assertIsNotNone(dialog.findChild(QScrollArea))
        dialog.reject()
        self.assertEqual(dialog.password.text(),'');self.assertEqual(dialog.confirm.text(),'')
        self.assertEqual(dialog.recovery.answers[0].text(),'');self.assertEqual(dialog.recovery.key_label.text(),'')

    def test_picture_reencodes_raster_and_rejects_svg(self):
        from PyQt5.QtGui import QImage
        from originos.installer_accounts_ui import normalized_avatar
        with tempfile.TemporaryDirectory() as temp:
            image=QImage(700,500,QImage.Format_RGB32);image.fill(0x5599aa)
            path=Path(temp)/'photo.jpg';self.assertTrue(image.save(str(path),'JPEG'))
            encoded=normalized_avatar(path);raw=base64.b64decode(encoded)
            self.assertEqual(raw[:8],b'\x89PNG\r\n\x1a\n')
            self.assertLessEqual(int.from_bytes(raw[16:20],'big'),256)
            path=Path(temp)/'bad.svg';path.write_text('<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"/>')
            with self.assertRaises(ValueError):normalized_avatar(path)


if __name__=='__main__':unittest.main()
