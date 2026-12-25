import unittest
from originos.account_migration import migration_version


class MigrationTests(unittest.TestCase):
    def test_image_live_fresh_and_foreign_never_offer_legacy_skip(self):
        old = 'ID=solaros\nVERSION_ID="0.2.0"\n'
        self.assertIsNone(migration_version('0.2.0', old, image_build=True))
        self.assertIsNone(migration_version('0.2.0', old, live=True))
        for release in ('ID=solaros\nVERSION_ID=0.2.3', 'ID=debian\nVERSION_ID=13', 'ID=ubuntu\nVERSION_ID=0.2.0'):
            self.assertIsNone(migration_version('', release))

    def test_supported_legacy_and_bridge_upgrade_uses_pre_metadata_version(self):
        for version in ('0.1.1', '0.1.2', '0.2.0', '0.2.0+updater3', '0.2.1', '0.2.2'):
            self.assertEqual(migration_version(version, 'ID=solaros\nVERSION_ID=0.2.3'), version)
        self.assertEqual(migration_version('', 'ID=originos\nVERSION_ID="0.1.1"'), '0.1.1')
        self.assertEqual(migration_version('0.2.0', 'ID=debian\nVERSION_ID=13'), '0.2.0')
        for version in ('0.1.0', '0.2.3', '0.3.0', '13', '../0.2.0', '0.2.0\n0.2.1'):
            self.assertIsNone(migration_version(version, 'ID=solaros\nVERSION_ID=0.2.3'))
