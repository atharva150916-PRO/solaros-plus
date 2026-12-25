"""USB maintenance command fixtures. Never inspect or modify real devices."""
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
from types import SimpleNamespace
import tempfile
import unittest
from unittest.mock import patch

from originos import usb_backend as usb


def fixture(mount='/media/alex/DATA', *, system=False, transport='usb', removable=False):
    part = {'name': 'sdb1', 'path': '/dev/sdb1', 'type': 'part', 'size': 8 * 1024**3,
            'fstype': 'vfat', 'uuid': 'ABCD-1234', 'label': 'DATA', 'ro': False,
            'maj:min': '8:17', 'mountpoints': [mount] if mount else []}
    disk = {'name': 'sdb', 'path': '/dev/sdb', 'type': 'disk', 'tran': transport,
            'rm': removable, 'ro': '0', 'size': 8 * 1024**3, 'model': 'Fixture USB',
            'serial': 'fixture-serial', 'maj:min': '8:16', 'children': [part]}
    if system:
        disk['children'].append(dict(part, path='/dev/sdb2', mountpoints=['/']))
    return {'blockdevices': [disk]}


class UsbTests(unittest.TestCase):
    def volume(self, mount=''):
        return usb.discover_volumes(fixture(mount))[0]

    def test_only_usb_or_real_removable_flags_and_leaf_volumes(self):
        result = usb.discover_volumes(fixture())
        self.assertEqual([v.path for v in result], ['/dev/sdb1'])
        self.assertFalse(result[0].read_only)
        self.assertEqual(usb.discover_volumes(fixture(transport='sata', removable='0')), ())
        self.assertEqual(len(usb.discover_volumes(fixture(transport='sata', removable='1'))), 1)

    def test_system_live_home_and_active_swap_drive_excluded_entirely(self):
        for mount in ('/', '/boot/efi', '/usr/local', '/home/alex', '/run/live/medium', '/lib/live/mount/medium'):
            with self.subTest(mount=mount):
                self.assertEqual(usb.discover_volumes(fixture(mount)), ())
        self.assertEqual(usb.discover_volumes(fixture(system=True)), ())
        data = fixture()
        data['blockdevices'][0]['children'].append({'type': 'part', 'fstype': 'swap', 'mountpoints': ['[SWAP]']})
        self.assertEqual(usb.discover_volumes(data), ())

    def test_changed_or_removed_identity_refused(self):
        first = self.volume()
        data = fixture('')
        data['blockdevices'][0]['serial'] = 'replacement'
        for replacement in ((), usb.discover_volumes(data)):
            with self.assertRaises(usb.UsbError):
                usb.selected_volume(first.path, first.fingerprint, reader=lambda: replacement)

    def test_mount_requeries_state_and_handles_failure(self):
        before = self.volume()
        after = replace(before, mountpoint='/media/alex/DATA')
        states = iter([(before,), (after,)])
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return SimpleNamespace(returncode=0)
        self.assertEqual(usb.mount_volume(before, reader=lambda: next(states), run=run), after)
        self.assertEqual(commands, [['/usr/bin/udisksctl', 'mount', '--block-device', '/dev/sdb1']])

    def request(self, volume, **extra):
        return dict(action='format', path=volume.path, fingerprint=volume.fingerprint,
                    filesystem='vfat', label='SOLAROS', **extra)

    def test_format_only_selected_revalidated_block_volume_with_literal_options(self):
        volume = self.volume('/media/alex/DATA')
        unmounted = replace(volume, mountpoint='')
        states = iter([(volume,), (unmounted,)])
        commands = []
        def run(command, **kwargs):
            self.assertFalse(kwargs.get('shell', False))
            commands.append(command)
            return SimpleNamespace(returncode=0)
        result = usb.format_volume(self.request(volume), run=run, reader=lambda: next(states),
                                   device_stat=lambda path: SimpleNamespace(st_mode=stat.S_IFBLK | 0o660))
        self.assertTrue(result['ok'])
        self.assertIn('unmount', commands[0])
        self.assertIn('/org/freedesktop/UDisks2/block_devices/sdb1', commands[1])
        self.assertEqual(commands[1][-2:], ['vfat', "{'label': <'SOLAROS'>}"])

    def test_format_rejects_readonly_regular_symlink_unknown_fs_and_injection(self):
        volume = self.volume()
        for mode in (stat.S_IFREG, stat.S_IFLNK):
            with self.assertRaises(usb.UsbError):
                usb.format_volume(self.request(volume), reader=lambda: (volume,),
                                  device_stat=lambda path: SimpleNamespace(st_mode=mode))
        for field, value in (('filesystem', 'ext4'), ('label', "x'>};$(x)"), ('label', ''), ('action', 'wipe')):
            req = self.request(volume); req[field] = value
            with self.assertRaises(usb.UsbError):
                usb.format_volume(req, reader=lambda: (volume,), run=lambda *a, **k: self.fail('Command ran'))
        with self.assertRaises(usb.UsbError):
            usb.format_volume(self.request(volume), reader=lambda: (replace(volume, read_only=True),))

    def test_change_after_unmount_aborts_format(self):
        volume = self.volume('/media/alex/DATA')
        calls = []
        states = iter([(volume,), ()])
        def run(command, **kwargs):
            calls.append(command)
            return SimpleNamespace(returncode=0)
        with self.assertRaises(usb.UsbError):
            usb.format_volume(self.request(volume), run=run, reader=lambda: next(states),
                              device_stat=lambda path: SimpleNamespace(st_mode=stat.S_IFBLK))
        self.assertEqual(len(calls), 1)
        self.assertIn('unmount', calls[0])

    def test_scanner_requires_definitions_and_never_deletes_or_follows_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            volume = self.volume(str(directory))
            with patch.object(usb.shutil, 'which', return_value='/usr/bin/clamscan'):
                with self.assertRaisesRegex(usb.UsbError, 'definitions'):
                    usb.scan_command(volume, reader=lambda: (volume,), database=directory)
                (directory / 'main.cvd').write_bytes(b'fixture')
                (directory / 'daily.cld').write_bytes(b'fixture')
                command = usb.scan_command(volume, reader=lambda: (volume,), database=directory)
            self.assertIn('--follow-dir-symlinks=0', command)
            self.assertIn('--max-dir-recursion=30', command)
            self.assertIn('--cross-fs=no', command)
            self.assertEqual(command[-2:], ['--', str(directory)])
            self.assertFalse(any(value.startswith(('--remove', '--move', '--copy')) for value in command))

    def test_administrator_background_updater_is_not_started_or_cancelled_by_gui_job(self):
        commands = []
        def run(command, **kwargs):
            commands.append(command)
            return SimpleNamespace(returncode=0)
        with self.assertRaisesRegex(usb.UsbError, 'background definition updater is running'):
            usb.refresh_definitions(run)
        self.assertEqual(len(commands), 1)
        self.assertFalse(any('freshclam' == Path(c[0]).name for c in commands))

    def test_quick_scan_skips_archive_contents_and_full_inspects_them(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            volume = self.volume(str(directory))
            (directory / 'main.cvd').write_bytes(b'fixture')
            (directory / 'daily.cvd').write_bytes(b'fixture')
            with patch.object(usb.shutil, 'which', return_value='/usr/bin/clamscan'):
                quick = usb.scan_command(volume, mode='quick', reader=lambda: (volume,), database=directory)
                full = usb.scan_command(volume, mode='full', reader=lambda: (volume,), database=directory)
                with self.assertRaises(usb.UsbError):
                    usb.scan_command(volume, mode='untrusted', reader=lambda: (volume,), database=directory)
            self.assertIn('--scan-archive=no', quick)
            self.assertIn('--scan-archive=yes', full)
            for command in (quick, full):
                self.assertIn('--follow-dir-symlinks=0', command)
                self.assertIn('--cross-fs=no', command)

    def test_full_format_requests_documented_zero_erase_only_after_same_safety_checks(self):
        volume = self.volume()
        commands = []
        def run(command, **kwargs):
            commands.append((command, kwargs))
            return SimpleNamespace(returncode=0)
        request = self.request(volume); request['method'] = 'full'
        usb.format_volume(request, run=run, reader=lambda: (volume,),
                          device_stat=lambda path: SimpleNamespace(st_mode=stat.S_IFBLK))
        self.assertEqual(commands[0][0][-1], "{'label': <'SOLAROS'>, 'erase': <'zero'>}")
        self.assertEqual(commands[0][1]['timeout'], 86400)
        request['method'] = 'unsafe'
        with self.assertRaises(usb.UsbError):
            usb.format_volume(request, run=lambda *a, **k: self.fail('Command ran'))


if __name__ == '__main__':
    unittest.main()
