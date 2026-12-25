"""Private profile fixtures; no host account or login configuration writes."""
import base64
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import pwd
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'rootfs/usr/lib/originos'))
from originos import profile_backend as profiles


def user(name='alex', uid=1000, home='/home/alex'):
    return pwd.struct_passwd((name, 'x', uid, uid, name.title(), home, '/bin/bash'))


def png(width=2, height=2, color=6, *, raster=None, extra=b''):
    header = struct.pack('!IIBBBBB', width, height, 8, color, 0, 0, 0)
    raster = raster if raster is not None else (b'\0' + b'\x80' * width * (4 if color == 6 else 3)) * height
    return (profiles.PNG_SIGNATURE + profiles._chunk(b'IHDR', header) + extra
            + profiles._chunk(b'IDAT', zlib.compress(raster)) + profiles._chunk(b'IEND', b''))


class FakeSystem:
    def __init__(self, people=None, active=True):
        self.people = people if people is not None else [user(), user('sam', 1001)]
        self.active = active
    def users(self): return self.people
    def user(self, name):
        for item in self.people:
            if item.pw_name == name: return item
        raise profiles.AccountError('Choose a local personal account.', 'invalid_user')
    def local_session(self, uid): return {'id': 'c1'} if self.active and uid == 1000 else None


class PngTests(unittest.TestCase):
    def test_rgb_rgba_and_metadata_are_normalized_without_a_root_gui_decoder(self):
        for color in (2, 6):
            data = png(color=color, extra=profiles._chunk(b'tEXt', b'Author\0private name'))
            fixed = profiles.validate_png(data)
            self.assertNotIn(b'private name', fixed)
            self.assertEqual(profiles.validate_png(fixed), fixed)
            self.assertEqual(profiles.decode_png(base64.b64encode(data).decode()), fixed)

    def test_malformed_crc_truncation_trailing_payload_and_critical_chunk_fail(self):
        data = png()
        variants = [data[:-1], data + b'payload', data[:30] + bytes([data[30] ^ 1]) + data[31:],
                    png(extra=profiles._chunk(b'PLTE', b'\0\0\0')),
                    png(extra=profiles._chunk(b'acTL', b'\0' * 8))]
        for item in variants:
            with self.subTest(item=item[:25]), self.assertRaises(profiles.ProfileError):
                profiles.validate_png(item)

    def test_pixel_bounds_formats_and_raster_filter_values_are_enforced(self):
        for data in (png(513, 1), png(0, 1), png(color=3), png(raster=b'\x05' + b'\0' * 17)):
            with self.assertRaises(profiles.ProfileError): profiles.validate_png(data)

    def test_inflation_bomb_and_concatenated_zlib_stream_are_bounded(self):
        header = profiles._chunk(b'IHDR', struct.pack('!IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
        for compressed in (zlib.compress(b'\0' * 2_000_000), zlib.compress(b'\0' * 5) + zlib.compress(b'x')):
            image = profiles.PNG_SIGNATURE + header + profiles._chunk(b'IDAT', compressed) + profiles._chunk(b'IEND', b'')
            with self.assertRaises(profiles.ProfileError): profiles.validate_png(image)

    def test_noncontiguous_idat_and_unsupported_base64_are_rejected(self):
        header = profiles._chunk(b'IHDR', struct.pack('!IIBBBBB', 1, 1, 8, 6, 0, 0, 0))
        data = (profiles.PNG_SIGNATURE + header + profiles._chunk(b'IDAT', b'x')
                + profiles._chunk(b'pHYs', b'\0' * 9) + profiles._chunk(b'IDAT', b'y')
                + profiles._chunk(b'IEND', b''))
        with self.assertRaises(profiles.ProfileError): profiles.validate_png(data)
        for value in ('!!!', 'A' * 524289, None, True):
            with self.assertRaises(profiles.ProfileError): profiles.decode_png(value)


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.parent = Path(self.temp.name)
        self.directory = self.parent / 'profiles'
        self.now = 1000
        self.store = profiles.ProfileStore(self.directory, owner=os.getuid(), now=lambda: self.now)
        self.system = FakeSystem()
        self.service = profiles.ProfileService(self.store, self.system)

    def test_only_own_active_local_identity_can_set_a_picture(self):
        request = {'action': 'set', 'png': base64.b64encode(png()).decode()}
        path = Path(self.service.request(request, 1000)['path'])
        self.assertEqual(path.name, '1000-alex.png')
        self.assertEqual(path.stat().st_mode & 0o777, 0o644)
        self.assertEqual(path.stat().st_uid, os.getuid())
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o755)
        for caller in (0, 112, 999, 65534, True, '1000'):
            with self.assertRaises(profiles.ProfileError): self.service.request(request, caller)
        self.system.active = False
        with self.assertRaises(profiles.ProfileError): self.service.request(request, 1000)

    def test_caller_cannot_supply_another_username_path_or_target_uid(self):
        request = {'action': 'set', 'png': base64.b64encode(png()).decode()}
        for key, value in (('username', 'sam'), ('uid', 1001), ('path', '/etc/passwd')):
            with self.assertRaises(profiles.ProfileError): self.service.request({**request, key: value}, 1000)
        self.assertFalse(self.directory.exists())

    def test_symlink_and_hardlink_targets_are_rejected_without_changing_victims(self):
        self.directory.mkdir(mode=0o755)
        victim = self.parent / 'keep'; victim.write_bytes(b'keep'); victim.chmod(0o644)
        target = self.directory / '1000-alex.png'
        target.symlink_to(victim)
        with self.assertRaises((profiles.ProfileError, OSError)): self.store.set(user(), png(), rate_limit=False)
        self.assertEqual(victim.read_bytes(), b'keep')
        target.unlink(); os.link(victim, target)
        with self.assertRaises(profiles.ProfileError): self.store.set(user(), png(), rate_limit=False)
        self.assertEqual(victim.read_bytes(), b'keep')

    def test_directory_and_parent_permissions_remain_protected(self):
        self.directory.symlink_to(self.parent)
        with self.assertRaises((profiles.ProfileError, OSError)): self.store.set(user(), png())
        self.directory.unlink(); self.directory.mkdir(mode=0o777); self.directory.chmod(0o777)
        with self.assertRaises(profiles.ProfileError): self.store.set(user(), png())
        self.directory.chmod(0o755); self.parent.chmod(0o777)
        try:
            with self.assertRaises(profiles.ProfileError): self.store.set(user(), png())
        finally: self.parent.chmod(0o700)

    def test_new_public_directory_works_under_private_umask_without_relaxing_existing_dirs(self):
        old_umask = os.umask(0o077)
        try:
            self.store.set(user(), png())
        finally:
            os.umask(old_umask)
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o755)
        self.assertEqual((self.directory / '1000-alex.png').stat().st_mode & 0o777, 0o644)
        self.directory.chmod(0o750)
        with self.assertRaises(profiles.ProfileError): self.store.set(user(), png())
        self.assertEqual(self.directory.stat().st_mode & 0o777, 0o750)

    def test_rate_limit_is_durable_across_service_instances_and_install_seed_is_exempt(self):
        for _ in range(12): self.store.set(user(), png())
        other = profiles.ProfileStore(self.directory, owner=os.getuid(), now=lambda: self.now)
        with self.assertRaisesRegex(profiles.ProfileError, 'Wait'): other.set(user(), png())
        other.set(user(), png(), rate_limit=False)
        self.now += 60
        other.set(user(), png())

    def test_public_getter_uses_uid_and_name_and_refuses_bad_cache(self):
        path = self.store.set(user(), png())
        with patch.object(profiles, 'System', return_value=self.system):
            self.assertEqual(profiles.cached_profile_path('alex', directory=self.directory, owner=os.getuid()), path)
            self.assertIsNone(profiles.cached_profile_path('sam', directory=self.directory, owner=os.getuid()))
            self.system.people[0] = user('newname')
            self.assertIsNone(profiles.cached_profile_path('alex', directory=self.directory, owner=os.getuid()))
            self.system.people[0] = user()
            path.chmod(0o666)
            self.assertIsNone(profiles.cached_profile_path('alex', directory=self.directory, owner=os.getuid()))

    def test_migration_uses_exporter_not_root_reads_of_private_homes(self):
        calls = []
        def exporter(name):
            calls.append(name)
            if name == 'sam': raise profiles.ProfileError('no photo')
            return png()
        with patch.object(profiles, 'cached_profile_path', return_value=None):
            result = profiles.migrate_existing_profiles(self.system, self.store, exporter)
        self.assertEqual(calls, ['alex', 'sam'])
        self.assertEqual(result, {'migrated': 1, 'skipped': 1})
        self.assertTrue((self.directory / '1000-alex.png').is_file())


class EntryPointTests(unittest.TestCase):
    def run_main(self, args, *, uid=0, euid=0, environment=None, request=None):
        output = io.StringIO()
        stdin = type('Input', (), {'buffer': io.BytesIO(json.dumps(request or {}).encode())})()
        with patch.object(profiles.os, 'getuid', return_value=uid), patch.object(profiles.os, 'geteuid', return_value=euid), patch.dict(profiles.os.environ, environment or {}, clear=True), patch.object(profiles.sys, 'stdin', stdin), redirect_stdout(output):
            code = profiles.helper_main(args)
        return code, json.loads(output.getvalue())

    def test_root_initializer_and_migration_cannot_be_invoked_through_pkexec(self):
        for args in (['--initialize-install'], ['--migrate-existing']):
            with patch.object(profiles, 'migrate_existing_profiles', side_effect=AssertionError('not authorized')):
                code, result = self.run_main(args, environment={'PKEXEC_UID': '1000'})
            self.assertEqual(code, 1); self.assertEqual(result['code'], 'forbidden')

    def test_initializer_targets_only_system_validated_local_user(self):
        system = FakeSystem(); data = png(); encoded = base64.b64encode(data).decode()
        with patch.object(profiles, 'System', return_value=system), patch.object(profiles, 'ProfileStore') as store:
            store.return_value.set.return_value = Path('/var/lib/solaros-profiles/1000-alex.png')
            code, result = self.run_main(['--initialize-install'], request={'username': 'alex', 'png': encoded})
            self.assertEqual(code, 0); self.assertTrue(result['ok'])
            self.assertEqual(store.return_value.set.call_args.args[0].pw_name, 'alex')
            self.assertFalse(store.return_value.set.call_args.kwargs['rate_limit'])
            code, result = self.run_main(['--initialize-install'], request={'username': 'root', 'png': encoded})
            self.assertEqual(code, 1)

    def test_exporter_normalizes_private_home_picture_as_its_real_user(self):
        if not profiles.MIN_UID <= os.getuid() <= profiles.MAX_UID:
            self.skipTest('Unprivileged personal UID required for actual export fixture')
        from PyQt5.QtGui import QImage, QColor
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary); home.chmod(0o700)
            image = QImage(20, 20, QImage.Format_Indexed8)
            image.setColorTable([QColor('red').rgba()]); image.fill(0)
            self.assertTrue(image.save(str(home / '.face'), 'PNG'))
            system = FakeSystem([user(uid=os.getuid(), home=str(home))])
            result = profiles.export_own_picture(system)
            normalized = profiles.decode_png(result['png'])
            self.assertEqual(struct.unpack('!IIBBBBB', normalized[16:29])[-5:], (8, 6, 0, 0, 0))

    def test_root_or_mismatched_uid_cannot_export_private_home(self):
        for uid, euid in ((0, 0), (1000, 0)):
            with patch.object(profiles.os, 'getuid', return_value=uid), patch.object(profiles.os, 'geteuid', return_value=euid):
                with self.assertRaises(profiles.ProfileError): profiles.export_own_picture(FakeSystem())

    def test_helper_errors_do_not_echo_picture_or_arbitrary_request_data(self):
        code, result = self.run_main([], environment={'PKEXEC_UID': '1000'}, request={'action': 'set', 'png': 'private-image-payload'}, uid=0)
        self.assertEqual(code, 1)
        self.assertNotIn('private-image-payload', json.dumps(result))

    def test_fixed_unprivileged_exporter_command_and_bounded_child_output(self):
        calls = []
        expected = profiles.validate_png(png())
        data = json.dumps({'ok': True, 'png': base64.b64encode(expected).decode()})
        def popen(arguments, **kwargs):
            calls.append((arguments, kwargs))
            return subprocess.Popen(['/usr/bin/python3', '-I', '-c', 'print(' + repr(data) + ')'], **kwargs)
        self.assertEqual(profiles._export_as_user('alex', popen=popen), expected)
        self.assertEqual(calls[0][0], ['/usr/sbin/runuser', '--user', 'alex', '--', profiles.HELPER_PATH, '--export-own'])
        self.assertEqual(calls[0][1]['env'], profiles.SAFE_ENV)
        self.assertIs(calls[0][1]['stdin'], subprocess.DEVNULL)
        def oversized(arguments, **kwargs):
            return subprocess.Popen(['/usr/bin/python3', '-I', '-c', "import sys; sys.stdout.write('x' * 600000); sys.stdout.flush()"], **kwargs)
        with self.assertRaisesRegex(profiles.ProfileError, 'too large'):
            profiles._export_as_user('alex', popen=oversized)


if __name__ == '__main__': unittest.main()
