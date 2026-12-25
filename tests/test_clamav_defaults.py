import os
from pathlib import Path
import tempfile
import unittest

from originos.clamav_defaults import AUTOMATIC_UNITS, configure_clamav, masked_automatic_units


class ClamavDefaultsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.units = self.root / 'etc/systemd/system'
        self.units.mkdir(parents=True)

    def test_stock_once_timer_and_daemon_are_masked_idempotently_and_stock_enablement_removed(self):
        wants = self.units / 'multi-user.target.wants'; wants.mkdir()
        timers = self.units / 'timers.target.wants'; timers.mkdir()
        for name in AUTOMATIC_UNITS:
            parent = timers if name.endswith('.timer') else wants
            (parent / name).symlink_to('/usr/lib/systemd/system/' + name)
        self.assertEqual(configure_clamav(self.root), AUTOMATIC_UNITS)
        self.assertEqual(masked_automatic_units(self.root), AUTOMATIC_UNITS)
        self.assertFalse(any(wants.iterdir()))
        self.assertFalse(any(timers.iterdir()))
        for name in AUTOMATIC_UNITS:
            self.assertEqual(os.readlink(self.units / name), '/dev/null')
        self.assertEqual(configure_clamav(self.root), AUTOMATIC_UNITS)

    def test_custom_unit_dropin_or_custom_alias_and_unrelated_engine_remain(self):
        custom = self.units / AUTOMATIC_UNITS[0]; custom.write_text('[Service]\nExecStart=/custom\n')
        dropin = self.units / (AUTOMATIC_UNITS[1] + '.d'); dropin.mkdir()
        (dropin / 'local.conf').write_text('[Timer]\nOnCalendar=weekly\n')
        (self.units / AUTOMATIC_UNITS[2]).symlink_to('/custom/freshclam.service')
        engine = self.units / 'clamav-daemon.service'; engine.write_text('keep')
        self.assertEqual(configure_clamav(self.root), ())
        self.assertIn('/custom', custom.read_text())
        self.assertEqual(engine.read_text(), 'keep')
        self.assertTrue(dropin.is_dir())

    def test_symlink_unit_directory_is_not_followed(self):
        self.units.rmdir()
        outside = self.root / 'outside'; outside.mkdir()
        self.units.symlink_to(outside)
        with self.assertRaises(ValueError):
            configure_clamav(self.root)
        self.assertEqual(list(outside.iterdir()), [])
