"""Exercise upgrade hooks with temporary paths and recorded service commands."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AUDIO = ROOT / "rootfs/usr/lib/originos/solaros-audio-refresh-users"
loader = importlib.machinery.SourceFileLoader("audio_refresh_test", str(AUDIO))
spec = importlib.util.spec_from_loader(loader.name, loader)
refresh = importlib.util.module_from_spec(spec)
loader.exec_module(refresh)


class AudioRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.uid = max(os.getuid(), 1000)
        self.owner = self.uid
        self.manager = self.root / "run/systemd/system"
        self.manager.mkdir(parents=True)
        self.runtime = self.root / "run/user" / str(self.uid)
        self.runtime.mkdir(parents=True, mode=0o700)
        self.runtime.chmod(0o700)
        self.bus = socket.socket(socket.AF_UNIX)
        self.bus.bind(str(self.runtime / "bus"))
        self.addCleanup(self.bus.close)

    def run_main(self, run, euid=0):
        original_lstat = Path.lstat
        def resolve(value):
            if str(value) == "/run/systemd/system":
                return self.manager
            if str(value) == "/run/user":
                return self.root / "run/user"
            raise AssertionError("Unexpected absolute path lookup: " + str(value))
        def runtime_stat(path):
            info = original_lstat(path)
            return SimpleNamespace(st_mode=info.st_mode, st_uid=self.owner) if path == self.runtime else info
        with mock.patch.object(refresh, "Path", side_effect=resolve), mock.patch.object(refresh.os, "geteuid", return_value=euid), mock.patch.object(refresh.pwd, "getpwuid", return_value=SimpleNamespace(pw_name="desktop-user")), mock.patch.object(refresh.subprocess, "run", side_effect=run) as commands, mock.patch.object(Path, "lstat", runtime_stat):
            refresh.main()
        return commands

    def list_users(self, args, **kwargs):
        return subprocess.CompletedProcess(args, 0, f"{self.uid} ignored-display-name\n", "")

    def test_refresh_uses_user_bus_and_starts_only_solaros_session_unit(self):
        commands = self.run_main(self.list_users)
        calls = commands.call_args_list
        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0].args[0], ["/usr/bin/loginctl", "list-users", "--no-legend", "--no-pager"])
        prefix = ["/usr/sbin/runuser", "--user=desktop-user", "--", "/usr/bin/env", "XDG_RUNTIME_DIR=" + str(self.runtime), "DBUS_SESSION_BUS_ADDRESS=unix:path=" + str(self.runtime / "bus"), "/usr/bin/systemctl", "--user"]
        self.assertEqual(calls[1].args[0], prefix + ["daemon-reload"])
        self.assertEqual(calls[2].args[0], prefix + ["start", "--no-block", "solaros-session-audio.service"])
        for call in calls:
            self.assertEqual(call.kwargs["timeout"], 8)
            self.assertFalse(call.kwargs["check"])
            self.assertFalse(any(arg in call.args[0] for arg in ("unmask", "enable", "restart", "--global")))

    def test_non_root_and_non_systemd_hosts_do_not_run_commands(self):
        commands = self.run_main(self.list_users, euid=1000)
        commands.assert_not_called()
        self.manager.rmdir()
        commands = self.run_main(self.list_users)
        commands.assert_not_called()

    def test_system_and_malformed_user_records_are_ignored(self):
        def users(args, **kwargs):
            return subprocess.CompletedProcess(args, 0, "0 root\n42 daemon\nnot-a-uid malformed\n\n", "")
        commands = self.run_main(users)
        self.assertEqual(commands.call_count, 1)

    def test_insecure_runtime_permissions_and_owner_skip_audio_refresh(self):
        self.runtime.chmod(0o755)
        self.assertEqual(self.run_main(self.list_users).call_count, 1)
        self.runtime.chmod(0o700)
        self.owner = self.uid + 1
        self.assertEqual(self.run_main(self.list_users).call_count, 1)

    def test_runtime_symlink_and_non_socket_bus_are_rejected(self):
        self.bus.close()
        (self.runtime / "bus").unlink()
        (self.runtime / "bus").write_text("not a session bus")
        self.assertEqual(self.run_main(self.list_users).call_count, 1)
        original = self.runtime.with_name(str(self.uid) + "-real")
        self.runtime.rename(original)
        self.runtime.symlink_to(original)
        self.assertEqual(self.run_main(self.list_users).call_count, 1)

    def test_service_failure_is_bounded_and_leaves_masks_untouched(self):
        def command(args, **kwargs):
            if args[0] == "/usr/bin/loginctl":
                return self.list_users(args, **kwargs)
            if args[-1] == "daemon-reload":
                raise subprocess.TimeoutExpired(args, 8)
            raise AssertionError("Audio start should be skipped after user manager timeout")
        commands = self.run_main(command)
        self.assertEqual(commands.call_count, 2)


class PostinstTests(unittest.TestCase):
    """Only rooted copies of postinst run; every service helper is a stub."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fake = self.root / "fake-root"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "commands.jsonl"
        self.environment = dict(os.environ, PATH=str(self.bin) + ":/usr/bin:/bin", SOLAROS_TEST_COMMAND_LOG=str(self.log))
        for name in ("systemctl", "update-initramfs", "update-grub", "id", "plymouth-set-default-theme"):
            self.stub(self.bin / name)
        for name in ("solaros-system-defaults", "solaros-audio-refresh-users", "solaros-clock-sync", "solaros-accounts-migrate", "solaros-clamav-refresh"):
            self.stub(self.fake / "usr/lib/originos" / name)
        self.stub(self.fake / "usr/lib/solaros-plus/solaros-profile-helper")
        self.postinst = self.root / "postinst"
        text = (ROOT / "packaging/postinst").read_text()
        for absolute in ("/var/lib/originos-updates", "/usr/lib/originos", "/usr/lib/solaros-plus", "/run/systemd/system", "/boot/grub/grub.cfg"):
            text = text.replace(absolute, str(self.fake) + absolute)
        # No unrooted filesystem targets or real absolute helpers remain.
        self.assertNotIn(" /var/lib/originos-updates", text)
        self.assertNotIn("        /usr/lib/originos/", text)
        self.postinst.write_text(text)

    def stub(self, path):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('''#!/usr/bin/python3
import json, os, pathlib, sys
name = pathlib.Path(sys.argv[0]).name
with open(os.environ['SOLAROS_TEST_COMMAND_LOG'], 'a') as output:
    output.write(json.dumps([name] + sys.argv[1:]) + '\\n')
if name == 'id': print('0')
if name == 'plymouth-set-default-theme': print(os.environ.get('TEST_PLYMOUTH_THEME', 'originos'))
if name == 'solaros-audio-refresh-users' and os.environ.get('TEST_AUDIO_FAILURE') == '1': sys.exit(1)
if name == 'systemctl' and sys.argv[1:] == ['start', 'zramswap.service'] and os.environ.get('TEST_ZRAM_FAILURE') == '1': sys.exit(1)
''')
        path.chmod(0o755)

    def invoke(self, argument="configure", **environment):
        result = subprocess.run(["/bin/sh", str(self.postinst), argument], env={**self.environment, **environment}, capture_output=True, text=True, check=False)
        calls = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        return result, calls

    def seed_systemd_and_boot(self):
        (self.fake / "run/systemd/system").mkdir(parents=True)
        grub = self.fake / "boot/grub/grub.cfg"
        grub.parent.mkdir(parents=True)
        grub.write_text("existing GRUB configuration")

    def test_image_build_applies_defaults_but_never_starts_host_services(self):
        self.seed_systemd_and_boot()
        result, calls = self.invoke(ORIGINOS_IMAGE_BUILD="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [["solaros-accounts-migrate", ""], ["solaros-system-defaults", "/"], ["id", "-u"]])
        for relative, mode in (("var/lib/originos-updates", 0o755), ("var/lib/originos-updates/private", 0o700), ("var/lib/originos-updates/prepared", 0o700)):
            self.assertEqual((self.fake / relative).stat().st_mode & 0o777, mode)

    def test_installed_upgrade_refreshes_user_audio_and_selected_boot_assets(self):
        self.seed_systemd_and_boot()
        result, calls = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls[:2], [["solaros-accounts-migrate", ""], ["solaros-system-defaults", "/"]])
        self.assertIn(["systemctl", "daemon-reload"], calls)
        self.assertIn(["solaros-clock-sync"], calls)
        self.assertIn(["systemctl", "start", "zramswap.service"], calls)
        self.assertIn(["solaros-audio-refresh-users"], calls)
        self.assertIn(["update-initramfs", "-u", "-k", "all"], calls)
        self.assertIn(["update-grub"], calls)

    def test_custom_plymouth_theme_is_not_changed(self):
        result, calls = self.invoke(TEST_PLYMOUTH_THEME="administrator-theme")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(any(call[0] in ("update-initramfs", "systemctl", "solaros-audio-refresh-users", "solaros-clock-sync") for call in calls))
        self.assertFalse(any(len(call) > 1 and call[0] == "plymouth-set-default-theme" for call in calls))

    def test_audio_and_zram_start_failures_do_not_break_upgrade(self):
        self.seed_systemd_and_boot()
        result, calls = self.invoke(TEST_AUDIO_FAILURE="1", TEST_ZRAM_FAILURE="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(["solaros-audio-refresh-users"], calls)
        self.assertIn(["update-grub"], calls)

    def test_symlinked_update_state_is_rejected_without_touching_target(self):
        target = self.root / "keep"
        target.mkdir()
        marker = target / "marker"
        marker.write_text("unchanged")
        for suffix in ("", "/private", "/prepared"):
            with self.subTest(directory=suffix or "state root"):
                update = self.fake / ("var/lib/originos-updates" + suffix)
                update.parent.mkdir(parents=True, exist_ok=True)
                update.symlink_to(target)
                result, calls = self.invoke()
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("symlinked update directory", result.stderr)
                self.assertEqual(calls, [])
                self.assertEqual(marker.read_text(), "unchanged")
                self.assertEqual([marker], list(target.iterdir()))
                update.unlink()

    def test_non_configure_dpkg_actions_do_nothing(self):
        result, calls = self.invoke("abort-upgrade")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        self.assertFalse((self.fake / "var/lib/originos-updates").exists())


if __name__ == "__main__":
    unittest.main()
