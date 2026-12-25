"""Exercise NTP selection against fake roots and recorded systemctl calls."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "rootfs/usr/lib/originos/originos/clock_sync.py"
spec = importlib.util.spec_from_file_location("clock_sync_test", SCRIPT)
clock = importlib.util.module_from_spec(spec)
spec.loader.exec_module(clock)


class ClockSyncTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.write("usr/lib/systemd/system/systemd-timesyncd.service", "[Unit]\nDescription=NTP\n")
        self.link = self.root / "etc/systemd/system/sysinit.target.wants/systemd-timesyncd.service"

    def write(self, relative, contents):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def provider(self, name, provides="time-daemon"):
        self.write("var/lib/dpkg/status", f"Package: {name}\nStatus: install ok installed\nProvides: {provides}\n\n")

    def service_commands(self, active=(), enabled=()):
        def run(args, **kwargs):
            action, unit = args[1], args[-1]
            if action == "is-active":
                value = "active" if unit in active else "inactive"
                return subprocess.CompletedProcess(args, 0 if unit in active else 3, value + "\n", "")
            if action == "is-enabled":
                value = "enabled" if unit in enabled else "disabled"
                return subprocess.CompletedProcess(args, 0 if unit in enabled else 1, value + "\n", "")
            self.assertEqual(action, "start")
            self.assertIn("--no-block", args)
            return subprocess.CompletedProcess(args, 0, "", "")
        return mock.Mock(side_effect=run)

    def test_image_enables_timesyncd_once_without_running_a_command(self):
        with mock.patch.object(clock.subprocess, "run") as commands:
            clock.configure_clock(self.root)
            clock.configure_clock(self.root)
        commands.assert_not_called()
        self.assertTrue(self.link.is_symlink())
        self.assertEqual(os.readlink(self.link), "/usr/lib/systemd/system/systemd-timesyncd.service")

    def test_missing_timesyncd_does_not_create_a_dangling_default(self):
        (self.root / "usr/lib/systemd/system/systemd-timesyncd.service").unlink()
        clock.configure_clock(self.root)
        self.assertFalse(self.link.is_symlink())

    def test_legacy_lib_unit_location_is_used(self):
        (self.root / "usr/lib/systemd/system/systemd-timesyncd.service").unlink()
        self.write("lib/systemd/system/systemd-timesyncd.service", "[Unit]\n")
        clock.configure_clock(self.root)
        self.assertEqual(os.readlink(self.link), "/lib/systemd/system/systemd-timesyncd.service")

    def test_masks_and_custom_enablement_links_are_retained(self):
        for directory in ("etc/systemd/system", "run/systemd/system"):
            with self.subTest(directory=directory):
                mask = self.root / directory / clock.TIMESYNCD
                mask.parent.mkdir(parents=True, exist_ok=True)
                mask.symlink_to("/dev/null")
                clock.configure_clock(self.root)
                self.assertFalse(self.link.is_symlink())
                commands = self.service_commands(enabled=(clock.TIMESYNCD,))
                clock.start_clock(self.root, commands)
                commands.assert_not_called()
                self.assertEqual(os.readlink(mask), "/dev/null")
                mask.unlink()
        self.link.parent.mkdir(parents=True)
        self.link.symlink_to("/administrator/custom-timesyncd.service")
        clock.configure_clock(self.root)
        self.assertEqual(os.readlink(self.link), "/administrator/custom-timesyncd.service")

    def test_local_unit_replacement_is_not_enabled(self):
        self.write("etc/systemd/system/systemd-timesyncd.service", "# local clock policy\n")
        clock.configure_clock(self.root)
        self.assertFalse(self.link.is_symlink())

    def test_alternate_package_or_custom_unit_prevents_timesyncd_default(self):
        for name in ("chrony", "custom-ntp"):
            with self.subTest(package=name):
                self.provider(name, "another-interface,\n time-daemon (= 1)")
                clock.configure_clock(self.root)
                self.assertFalse(self.link.is_symlink())
                commands = self.service_commands(enabled=(clock.TIMESYNCD,))
                clock.start_clock(self.root, commands)
                commands.assert_not_called()
        (self.root / "var/lib/dpkg/status").unlink()
        self.write("etc/systemd/system/ntpd.service", "# custom NTP daemon\n")
        clock.configure_clock(self.root)
        self.assertFalse(self.link.is_symlink())

    def test_enabled_alternate_starts_and_disabled_alternative_is_preserved(self):
        self.provider("chrony")
        self.write("usr/lib/systemd/system/chrony.service", "[Unit]\n")
        commands = self.service_commands(enabled=("chrony.service", clock.TIMESYNCD))
        clock.start_clock(self.root, commands)
        self.assertEqual(commands.call_args_list[-1].args[0], ["/usr/bin/systemctl", "start", "--no-block", "chrony.service"])
        commands = self.service_commands(enabled=(clock.TIMESYNCD,))
        clock.start_clock(self.root, commands)
        self.assertFalse(any(call.args[0][1] == "start" for call in commands.call_args_list))

    def test_any_active_alternate_prevents_starting_a_second_daemon(self):
        for unit in ("chrony.service", "ntpd.service"):
            self.write("usr/lib/systemd/system/" + unit, "[Unit]\n")
        commands = self.service_commands(active=("ntpd.service",), enabled=("chrony.service", clock.TIMESYNCD))
        clock.start_clock(self.root, commands)
        self.assertFalse(any(call.args[0][1] == "start" for call in commands.call_args_list))

    def test_uncertain_or_transitioning_alternate_never_starts_another_daemon(self):
        for unit in ("chrony.service", "ntpd.service"):
            self.write("usr/lib/systemd/system/" + unit, "[Unit]\n")
        for state in ("activating", "deactivating", "unrecognized", "timeout"):
            with self.subTest(state=state):
                fallback = self.service_commands(enabled=("chrony.service",))
                def run(args, **kwargs):
                    if args[1:] == ["is-active", "ntpd.service"]:
                        if state == "timeout":
                            raise subprocess.TimeoutExpired(args, 8)
                        return subprocess.CompletedProcess(args, 3, state + "\n", "")
                    return fallback(args, **kwargs)
                commands = mock.Mock(side_effect=run)
                clock.start_clock(self.root, commands)
                self.assertFalse(any(call.args[0][1] == "start" for call in commands.call_args_list))

    def test_unknown_provider_prevents_starting_an_enabled_known_unit(self):
        self.provider("custom-ntp")
        self.write("usr/lib/systemd/system/ntpd.service", "[Unit]\n")
        commands = self.service_commands(enabled=("ntpd.service",))
        clock.start_clock(self.root, commands)
        commands.assert_not_called()

    def test_enabled_timesyncd_start_is_asynchronous_and_commands_are_bounded(self):
        commands = self.service_commands(enabled=(clock.TIMESYNCD,))
        clock.start_clock(self.root, commands)
        self.assertEqual(commands.call_args_list[-1].args[0], ["/usr/bin/systemctl", "start", "--no-block", clock.TIMESYNCD])
        for call in commands.call_args_list:
            self.assertEqual(call.kwargs["timeout"], 8)
            self.assertFalse(call.kwargs["check"])

    def test_disabled_timesyncd_and_query_timeout_do_not_start_services(self):
        commands = self.service_commands()
        clock.start_clock(self.root, commands)
        self.assertEqual(commands.call_count, 1)
        commands = mock.Mock(side_effect=subprocess.TimeoutExpired("systemctl", 8))
        clock.start_clock(self.root, commands)
        self.assertEqual(commands.call_count, 1)

    def test_runtime_hook_skips_images_nonroot_and_missing_systemd(self):
        for euid, image, systemd in ((1000, "", True), (0, "1", True), (0, "", False)):
            with self.subTest(euid=euid, image=image, systemd=systemd):
                with mock.patch.object(clock.os, "geteuid", return_value=euid), mock.patch.dict(clock.os.environ, {"ORIGINOS_IMAGE_BUILD": image}), mock.patch.object(Path, "is_dir", return_value=systemd), mock.patch.object(clock, "start_clock") as start:
                    clock.main()
                start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
