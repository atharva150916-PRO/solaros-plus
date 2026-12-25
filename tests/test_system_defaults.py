"""Run system-default migrations only against isolated temporary root trees."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "rootfs/usr/lib/originos/solaros-system-defaults"
loader = importlib.machinery.SourceFileLoader("system_defaults_test", str(SCRIPT))
spec = importlib.util.spec_from_loader(loader.name, loader)
defaults = importlib.util.module_from_spec(spec)
with mock.patch.object(sys, "path", [str(SCRIPT.parent)] + sys.path):
    loader.exec_module(defaults)


class SystemDefaultsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "etc").mkdir()

    def write(self, relative, contents):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def seed_release(self, hostname="originos", identity="originos", version="0.1.2"):
        self.write("etc/os-release", f'NAME="OriginOS"\nID={identity}\nVERSION_ID="{version}"\nCUSTOM_FIELD=keep\n')
        self.write("etc/hostname", hostname + "\n")
        self.write("etc/hosts", "127.0.0.1 localhost\n127.0.1.1 " + hostname + " alias\n192.0.2.30 originos\n")
        self.write("etc/issue", "OriginOS 0.1.2 \\n \\l\n")
        self.write("etc/issue.net", "OriginOS 0.1.2\n")
        self.write("etc/default/grub", 'GRUB_DISTRIBUTOR="OriginOS"\nGRUB_TIMEOUT=5\n')

    def seed_debian_solaros_payload(self, status="installed", version="0.2.0"):
        for relative in ("usr/bin/originos-session", "usr/lib/solaros-plus/solaros-patches-helper"):
            self.write(relative, "#!/bin/sh\nexit 0\n").chmod(0o755)
        self.write("usr/lib/originos/originos/__init__.py", '__version__ = "0.2.0"\n')
        self.write("usr/share/xsessions/originos.desktop", "[Desktop Entry]\nExec=/usr/bin/originos-session\nDesktopNames=SolarOS\n")
        self.write("var/lib/dpkg/status", f"Package: solaros-desktop\nStatus: install ok {status}\nVersion: {version}\n\n")

    def test_cli_migrates_stock_metadata_with_private_original_backup(self):
        self.seed_release()
        original = (self.root / "etc/os-release").read_text()
        completed = subprocess.run(["/usr/bin/python3", str(SCRIPT), str(self.root)], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        release = (self.root / "etc/os-release").read_text()
        self.assertIn('PRETTY_NAME="SolarOS+ 0.3.0"', release)
        self.assertIn('NAME="SolarOS+"', release)
        self.assertIn('VERSION_ID="0.3.0"', release)
        self.assertIn("ID=solaros", release)
        self.assertIn("VARIANT_ID=plus", release)
        self.assertIn("CUSTOM_FIELD=keep", release)
        self.assertEqual((self.root / "etc/hostname").read_text(), "solaros\n")
        self.assertEqual((self.root / "etc/hosts").read_text(), "127.0.0.1 localhost\n127.0.1.1\tsolaros alias\n192.0.2.30 originos\n")
        self.assertIn('GRUB_DISTRIBUTOR="SolarOS+"', (self.root / "etc/default/grub").read_text())
        backup = self.root / "var/lib/solaros-system-defaults/metadata-backup"
        self.assertEqual((backup / "os-release").read_text(), original)
        self.assertEqual((backup / "hostname").read_text(), "originos\n")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o700)
        self.assertEqual((backup / "os-release").stat().st_mode & 0o777, 0o600)
        defaults.migrate_metadata(self.root)
        self.assertEqual((backup / "os-release").read_text(), original)
        self.assertEqual((self.root / "etc/os-release").read_text(), release)

    def test_custom_hostnames_issue_and_boot_distributor_are_preserved(self):
        self.seed_release(hostname="research-laptop")
        self.write("etc/issue", "Authorized lab terminal\n")
        self.write("etc/default/grub", 'GRUB_DISTRIBUTOR="Research Lab"\n')
        before = {name: (self.root / name).read_text() for name in ("etc/hostname", "etc/hosts", "etc/issue", "etc/default/grub")}
        defaults.migrate_metadata(self.root)
        for relative, text in before.items():
            self.assertEqual((self.root / relative).read_text(), text)

    def test_hosts_adds_actual_solarosplus_hostname_and_preserves_other_records(self):
        self.write("etc/hostname", "SolarOSPlus\n")
        before = "127.0.0.1 localhost\n::1 localhost ip6-localhost\n192.0.2.3 solaros SolarOSPlus alias\n"
        hosts = self.write("etc/hosts", before)
        defaults.configure_hosts(self.root)
        expected = before + "127.0.1.1\tSolarOSPlus\n"
        self.assertEqual(hosts.read_text(), expected)
        defaults.configure_hosts(self.root)
        self.assertEqual(hosts.read_text(), expected)
        self.assertEqual((self.root / "etc/hostname").read_text(), "SolarOSPlus\n")

    def test_hosts_updates_only_stale_stock_loopback_name_and_retains_alias_and_comment(self):
        self.write("etc/hostname", "my-workstation\n")
        hosts = self.write("etc/hosts", "127.0.0.1 localhost\n  127.0.1.1 solaros originos printer  # my aliases\n::1 solaros\n192.0.2.3 originos\n")
        defaults.configure_hosts(self.root)
        expected = "127.0.0.1 localhost\n127.0.1.1\tmy-workstation printer # my aliases\n::1 solaros\n192.0.2.3 originos\n"
        self.assertEqual(hosts.read_text(), expected)
        defaults.configure_hosts(self.root)
        self.assertEqual(hosts.read_text(), expected)

    def test_hosts_existing_case_insensitive_alias_is_kept_without_duplicate(self):
        self.write("etc/hostname", "SolarOSPlus\n")
        before = "127.0.1.1 workstation.example solarosplus lab # SolarOSPlus\n127.0.0.1 localhost\n"
        hosts = self.write("etc/hosts", before)
        defaults.configure_hosts(self.root)
        self.assertEqual(hosts.read_text(), before)

    def test_hosts_preserves_custom_mapping_and_ignores_hostname_in_comments(self):
        self.write("etc/hostname", "lab-pc\n")
        before = "127.0.1.1 other-server alias # lab-pc"
        hosts = self.write("etc/hosts", before)
        defaults.configure_hosts(self.root)
        self.assertEqual(hosts.read_text(), before + "\n127.0.1.1\tlab-pc\n")

    def test_invalid_hostname_and_administrator_managed_hosts_are_untouched(self):
        hosts = self.write("etc/hosts", "administrator content\n")
        for name in ("two names\n", "first\nsecond\n", "bad;command\n", "-invalid\n"):
            with self.subTest(hostname=name):
                self.write("etc/hostname", name)
                defaults.configure_hosts(self.root)
                self.assertEqual(hosts.read_text(), "administrator content\n")
        self.write("etc/hostname", "SolarOSPlus\n")
        hosts.unlink()
        hosts.symlink_to("/administrator/managed/hosts")
        defaults.configure_hosts(self.root)
        self.assertEqual(os.readlink(hosts), "/administrator/managed/hosts")

    def test_stock_migration_does_not_duplicate_an_existing_actual_hostname(self):
        self.seed_release()
        before = "127.0.1.1 solaros originos alias # originos is a historical alias\n"
        hosts = self.write("etc/hosts", before)
        defaults.migrate_metadata(self.root)
        defaults.configure_hosts(self.root)
        self.assertEqual((self.root / "etc/hostname").read_text(), "solaros\n")
        self.assertEqual(hosts.read_text(), before)

    def test_installed_defaults_keep_ntp_enablement_under_administrator_control(self):
        # Mock every writer before exercising the installed-root CLI branch.
        for image in ("", "1"):
            with self.subTest(image_build=image):
                with mock.patch.object(sys, "argv", [str(SCRIPT)]), mock.patch.object(Path, "is_dir", return_value=True), mock.patch.object(defaults.os, "geteuid", return_value=0), mock.patch.dict(defaults.os.environ, {"ORIGINOS_IMAGE_BUILD": image}), mock.patch.object(defaults, "activate"), mock.patch.object(defaults, "install_configs"), mock.patch.object(defaults, "configure_zram"), mock.patch.object(defaults, "migrate_metadata"), mock.patch.object(defaults, "configure_hosts"), mock.patch.object(defaults, "configure_lightdm"), mock.patch.object(defaults, "configure_calamares"), mock.patch.object(defaults, "configure_clamav"), mock.patch.object(defaults, "configure_clock") as clock:
                    defaults.main()
                if image:
                    clock.assert_called_once_with(Path("/"))
                else:
                    clock.assert_not_called()

    def test_foreign_and_newer_systems_keep_release_metadata(self):
        for identity, version in (("debian", "13"), ("solaros", "0.3.1"), ("solaros", "1.0.0")):
            with self.subTest(identity=identity, version=version):
                self.seed_release(identity=identity, version=version)
                original = (self.root / "etc/os-release").read_text()
                defaults.migrate_metadata(self.root)
                self.assertEqual((self.root / "etc/os-release").read_text(), original)
                self.assertFalse((self.root / "var/lib/solaros-system-defaults").exists())

    def test_previous_solaros_release_metadata_upgrades_without_renaming_custom_host(self):
        self.seed_release(hostname="SolarOSPlus", identity="solaros", version="0.2.0")
        self.write("etc/issue", "SolarOS+ 0.2.0 Preview \\n \\l\n")
        defaults.migrate_metadata(self.root)
        self.assertIn('VERSION_ID="0.3.0"', (self.root / "etc/os-release").read_text())
        self.assertEqual((self.root / "etc/issue").read_text(), "SolarOS+ 0.3.0 \\n \\l\n")
        self.assertEqual((self.root / "etc/hostname").read_text(), "SolarOSPlus\n")
        backup = self.root / "var/lib/solaros-system-defaults/metadata-backup/os-release"
        self.assertIn('VERSION_ID="0.2.0"', backup.read_text())

    def test_debian_branded_solaros_metadata_is_repaired_during_install_and_image_setup(self):
        for status in ("installed", "unpacked", "half-configured"):
            with self.subTest(package_status=status):
                with tempfile.TemporaryDirectory() as temporary:
                    self.root = Path(temporary)
                    self.seed_release(hostname="SolarOSPlus", identity="debian", version="13")
                    self.write("etc/issue", "Debian GNU/Linux 13 \\n \\l\n")
                    self.write("etc/issue.net", "Debian GNU/Linux 13\n")
                    original = (self.root / "etc/os-release").read_text()
                    self.seed_debian_solaros_payload(status=status)
                    defaults.migrate_metadata(self.root)
                    release = (self.root / "etc/os-release").read_text()
                    self.assertIn("ID=solaros\n", release)
                    self.assertIn('VERSION_ID="0.3.0"', release)
                    self.assertEqual((self.root / "etc/hostname").read_text(), "SolarOSPlus\n")
                    self.assertTrue((self.root / "etc/issue").read_text().startswith("SolarOS+ "))
                    self.assertTrue((self.root / "etc/issue.net").read_text().startswith("SolarOS+ "))
                    backup = self.root / "var/lib/solaros-system-defaults/metadata-backup/os-release"
                    self.assertEqual(backup.read_text(), original)

    def test_debian_identity_requires_installed_plus_package_and_authentic_payload(self):
        self.seed_release(hostname="SolarOSPlus", identity="debian", version="13")
        original = (self.root / "etc/os-release").read_text()
        for status, version in (("config-files", "0.2.0"), ("half-installed", "0.2.0"), ("installed", "0.1.2")):
            with self.subTest(status=status, version=version):
                self.seed_debian_solaros_payload(status=status, version=version)
                defaults.migrate_metadata(self.root)
                self.assertEqual((self.root / "etc/os-release").read_text(), original)
        self.seed_debian_solaros_payload()
        self.write("usr/share/xsessions/originos.desktop", "[Desktop Entry]\nExec=/usr/bin/other-session\nDesktopNames=SolarOS\n")
        defaults.migrate_metadata(self.root)
        self.assertEqual((self.root / "etc/os-release").read_text(), original)
        self.seed_debian_solaros_payload()
        (self.root / "usr/lib/solaros-plus/solaros-patches-helper").unlink()
        defaults.migrate_metadata(self.root)
        self.assertEqual((self.root / "etc/os-release").read_text(), original)
        self.assertFalse((self.root / "var/lib/solaros-system-defaults").exists())

    def test_metadata_backup_symlink_is_rejected_before_any_migration(self):
        self.seed_release()
        original = (self.root / "etc/os-release").read_text()
        victim = self.root / "unchanged"
        victim.mkdir()
        state = self.root / "var/lib/solaros-system-defaults"
        state.parent.mkdir(parents=True)
        state.symlink_to(victim)
        with self.assertRaisesRegex(ValueError, "symlinked"):
            defaults.migrate_metadata(self.root)
        self.assertEqual((self.root / "etc/os-release").read_text(), original)
        self.assertEqual(list(victim.iterdir()), [])

    def test_manual_partitioning_and_32mib_efi_minimum_keep_existing_choices(self):
        partition = self.write("etc/calamares/modules/partition.conf", "allowManualPartitioning: false\ninitialPartitioningChoice: none\nefi:\n  mountPoint: /boot/efi\n  recommendedSize: 512MiB\n  minimumSize: 300MiB\ndefaultFileSystemType: ext4\n")
        defaults.install_configs(self.root)
        text = partition.read_text()
        self.assertIn("allowManualPartitioning: true", text)
        self.assertNotIn("allowManualPartitioning: false", text)
        self.assertIn("  minimumSize: 32MiB", text)
        self.assertIn("  recommendedSize: 512MiB", text)
        self.assertIn("initialPartitioningChoice: none", text)
        self.assertIn("defaultFileSystemType: ext4", text)
        defaults.install_configs(self.root)
        self.assertEqual(partition.read_text(), text)

    def test_missing_partition_keys_are_seeded_once(self):
        partition = self.write("etc/calamares/modules/partition.conf", "defaultFileSystemType: ext4\n")
        defaults.install_configs(self.root)
        text = partition.read_text()
        self.assertEqual(text.count("allowManualPartitioning: true"), 1)
        self.assertEqual(text.count("minimumSize: 32MiB"), 1)
        defaults.install_configs(self.root)
        self.assertEqual(partition.read_text(), text)

    def test_stock_installer_branding_changes_only_product_fields(self):
        stock = self.write("etc/calamares/branding/originos/branding.desc", "componentName: originos\nstrings:\n  productName: OriginOS\n  shortProductName: OriginOS\n  version: \"0.1.2\"\n  shortVersion: \"0.1.2\"\n  versionedName: OriginOS 0.1.2\n  shortVersionedName: OriginOS 0.1.2\n  bootloaderEntryName: OriginOS\n  productUrl: https://example.invalid/custom\nimages:\n  productLogo: custom-logo.png\n")
        custom = self.write("etc/calamares/branding/laboratory/branding.desc", "strings:\n  productName: Lab Desktop\n  version: custom\n")
        before_custom = custom.read_text()
        defaults.install_configs(self.root)
        text = stock.read_text()
        for field in ("  productName: SolarOS+", "  shortProductName: SolarOS+", '  version: "0.3.0"', '  shortVersion: "0.3.0"', "  versionedName: SolarOS+ 0.3.0", "  shortVersionedName: SolarOS+ 0.3.0", "  bootloaderEntryName: SolarOS+"):
            self.assertIn(field, text)
        self.assertIn("componentName: originos", text)
        self.assertIn("  productUrl: https://example.invalid/custom", text)
        self.assertIn("  productLogo: custom-logo.png", text)
        self.assertEqual(custom.read_text(), before_custom)
        defaults.install_configs(self.root)
        self.assertEqual(stock.read_text(), text)

    def test_os_prober_is_seeded_but_existing_administrator_policy_remains(self):
        defaults.install_configs(self.root)
        path = self.root / "etc/default/grub.d/61-solaros-os-prober.cfg"
        self.assertIn("GRUB_DISABLE_OS_PROBER=false", path.read_text())
        path.write_text("# administrator disabled discovery\nGRUB_DISABLE_OS_PROBER=true\n")
        defaults.install_configs(self.root)
        self.assertEqual(path.read_text(), "# administrator disabled discovery\nGRUB_DISABLE_OS_PROBER=true\n")

    def test_os_prober_masks_and_dangling_custom_symlinks_remain(self):
        path = self.root / "etc/default/grub.d/61-solaros-os-prober.cfg"
        path.parent.mkdir(parents=True)
        for target in ("/dev/null", "/administrator/nonexistent-custom-prober.cfg"):
            with self.subTest(target=target):
                path.symlink_to(target)
                defaults.install_configs(self.root)
                self.assertTrue(path.is_symlink())
                self.assertEqual(os.readlink(path), target)
                path.unlink()

    def test_firefox_adds_default_preferences_without_forcing_blocklist(self):
        path = self.write("usr/lib/firefox-esr/distribution/policies.json", json.dumps({"policies": {"DisableTelemetry": True, "Preferences": {"webgl.disabled": {"Value": True, "Status": "locked"}, "media.hardware-video-decoding.enabled": False, "browser.startup.homepage": "https://example.invalid"}}}))
        defaults.install_configs(self.root)
        policy = json.loads(path.read_text())
        preferences = policy["policies"]["Preferences"]
        self.assertEqual(preferences["webgl.disabled"], {"Value": True, "Status": "locked"})
        self.assertIs(preferences["media.hardware-video-decoding.enabled"], False)
        self.assertEqual(preferences["browser.startup.homepage"], "https://example.invalid")
        self.assertEqual(preferences["layers.acceleration.disabled"], {"Value": False, "Status": "default"})
        self.assertEqual(preferences["media.ffmpeg.vaapi.enabled"], {"Value": True, "Status": "default"})
        self.assertTrue(policy["policies"]["DisableTelemetry"])
        for key in ("webgl.force-enabled", "layers.acceleration.force-enabled", "gfx.webrender.all", "gfx.x11-egl.force-enabled"):
            self.assertNotIn(key, preferences)
        before = path.read_text()
        defaults.install_configs(self.root)
        self.assertEqual(path.read_text(), before)

    def test_malformed_firefox_policy_is_not_replaced(self):
        path = self.write("usr/lib/firefox-esr/distribution/policies.json", "administrator custom invalid JSON\n")
        defaults.install_configs(self.root)
        self.assertEqual(path.read_text(), "administrator custom invalid JSON\n")

    def test_user_audio_symlinks_preferences_and_system_unit_masks_survive(self):
        self.seed_release()
        preference = self.write("home/tester/.config/originos/preferences.json", '{"theme":"custom","audio_sink":"headphones"}\n')
        target = self.write("home/tester/custom-wireplumber.conf", "user audio choices\n")
        user_link = self.root / "home/tester/.config/wireplumber/wireplumber.conf"
        user_link.parent.mkdir(parents=True)
        user_link.symlink_to(target)
        mask = self.root / "etc/systemd/user/default.target.wants/wireplumber.service"
        mask.parent.mkdir(parents=True)
        mask.symlink_to("/dev/null")
        dangling = self.root / "etc/systemd/user/default.target.wants/pipewire.service"
        dangling.symlink_to("/administrator/custom-pipewire.service")
        replacement = self.write("etc/systemd/user/default.target.wants/pipewire-pulse.service", "custom unit override\n")
        before = preference.read_text()
        completed = subprocess.run(["/usr/bin/python3", str(SCRIPT), str(self.root)], capture_output=True, text=True, check=False)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(preference.read_text(), before)
        self.assertTrue(user_link.is_symlink())
        self.assertEqual(os.readlink(user_link), str(target))
        self.assertEqual(target.read_text(), "user audio choices\n")
        self.assertEqual(os.readlink(mask), "/dev/null")
        self.assertEqual(os.readlink(dangling), "/administrator/custom-pipewire.service")
        self.assertEqual(replacement.read_text(), "custom unit override\n")
        self.assertTrue((self.root / "etc/systemd/user/default.target.wants/solaros-session-audio.service").is_symlink())

    def test_zram_custom_values_remain_and_missing_defaults_are_idempotent(self):
        path = self.write("etc/default/zramswap", "# administrator choices\nexport ALGO=lz4\nPERCENT=25\n")
        defaults.configure_zram(self.root)
        text = path.read_text()
        self.assertIn("export ALGO=lz4", text)
        self.assertIn("PERCENT=25", text)
        self.assertNotIn("ALGO=zstd", text)
        self.assertIn("PRIORITY=100", text)
        defaults.configure_zram(self.root)
        self.assertEqual(path.read_text(), text)

    def test_missing_zram_configuration_uses_zstd_half_memory(self):
        defaults.configure_zram(self.root)
        text = (self.root / "etc/default/zramswap").read_text()
        for value in ("ALGO=zstd", "PERCENT=50", "PRIORITY=100"):
            self.assertIn(value, text)


if __name__ == "__main__":
    unittest.main()
