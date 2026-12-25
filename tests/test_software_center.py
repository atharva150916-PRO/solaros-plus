"""No package installation or source changes: all privileged commands are fake."""
from contextlib import contextmanager
import importlib
import io
import os
from pathlib import Path
import signal
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))
backend = importlib.import_module("originos.apps_backend")


@contextmanager
def no_lock():
    yield


class ApplicationInstallerTests(unittest.TestCase):
    def setUp(self):
        self.commands = []
        self.events = []

    def runner(self, command, emit):
        self.commands.append(command)
        return backend.CommandResult(0)

    def run_request(self, args, **kwargs):
        return backend.run_request(args, runner=kwargs.pop("runner", self.runner),
                                   emit=self.events.append, lock_factory=no_lock, **kwargs)

    def test_allowlist_rejects_commands_options_paths_and_chrome_as_apt(self):
        invalid = [[], ["install-apt"], ["install-apt", "bash"], ["install-apt", "../vlc"],
                   ["install-apt", "vlc;id"], ["install-apt", "--allow-unauthenticated"],
                   ["install-apt", "chrome"], ["install-apt", "vlc", "gimp"],
                   ["/bin/sh", "-c", "id"], ["install-google-chrome", "/tmp/app.deb"],
                   ["install-flatpak", "vlc"]]
        for args in invalid:
            with self.subTest(args=args):
                self.assertEqual(self.run_request(args), 1)
                self.assertFalse(self.events[-1]["ok"])
        self.assertEqual(self.commands, [])

    def test_fresh_empty_apt_cache_is_refreshed_before_each_install(self):
        for app_id in backend.APT_APPS:
            self.commands.clear()
            self.assertEqual(self.run_request(["install-apt", app_id]), 0)
            self.assertEqual(len(self.commands), 2)
            self.assertIn("update", self.commands[0])
            self.assertIn("--error-on=any", self.commands[0])
            self.assertIn("install", self.commands[1])
            self.assertEqual(self.commands[1][-1], backend.APT_APPS[app_id].package)
            self.assertTrue(all(command[0] == "/usr/bin/apt-get" for command in self.commands))
            self.assertEqual(self.events[-1]["state"], "installed")
            self.assertFalse(any("unauthenticated" in part for command in self.commands for part in command))

    def test_failed_refresh_never_attempts_install(self):
        def unavailable(command, emit):
            self.commands.append(command)
            return backend.CommandResult(100, "Temporary failure resolving deb.debian.org")
        self.assertEqual(self.run_request(["install-apt", "vlc"], runner=unavailable), 1)
        self.assertEqual(len(self.commands), 1)
        self.assertIn("connection", self.events[-1]["message"])

    def test_other_package_manager_lock_is_actionable(self):
        def busy(command, emit):
            return backend.CommandResult(100, "E: Could not get lock /var/lib/apt/lists/lock")
        self.assertEqual(self.run_request(["install-apt", "vlc"], runner=busy), 1)
        self.assertIn("package manager is busy", self.events[-1]["message"])

    def test_cancel_before_start_does_nothing(self):
        self.assertEqual(self.run_request(["install-apt", "gimp"], cancelled=lambda: True), 130)
        self.assertEqual(self.commands, [])
        self.assertEqual(self.events[-1]["state"], "cancelled")

    def test_cancellation_pipe_accepts_only_fixed_token_and_eof_does_not_abort(self):
        for value, expected in (("cancel\n", True), ("", False), ("install bash\n", False),
                                ("cancel;id\n", False), ("x" * 100 + "cancel\n", False)):
            with self.subTest(value=value):
                event = threading.Event()
                backend.watch_cancellation(io.StringIO(value), event)
                self.assertEqual(event.is_set(), expected)

    def test_cancel_during_refresh_finishes_step_and_skips_install(self):
        cancelled = [False]
        def refresh(command, emit):
            self.commands.append(command)
            cancelled[0] = True
            return backend.CommandResult(0)
        self.assertEqual(self.run_request(["install-apt", "gimp"], runner=refresh,
                                          cancelled=lambda: cancelled[0]), 130)
        self.assertEqual(len(self.commands), 1)
        self.assertIn("update", self.commands[0])

    def test_cancel_during_install_reports_actual_success_without_killing_dpkg(self):
        cancelled = [False]
        def install(command, emit):
            self.commands.append(command)
            if "install" in command:
                cancelled[0] = True
            return backend.CommandResult(0)
        self.assertEqual(self.run_request(["install-apt", "gimp"], runner=install,
                                          cancelled=lambda: cancelled[0]), 0)
        self.assertTrue(self.events[-1]["ok"])

    def test_install_failure_is_not_reported_as_installed(self):
        def fail_install(command, emit):
            return backend.CommandResult(100, "Not enough free disk space") if "install" in command else backend.CommandResult(0)
        self.assertEqual(self.run_request(["install-apt", "vlc"], runner=fail_install), 1)
        self.assertIn("disk space", self.events[-1]["message"])
        self.assertEqual(self.events[-1]["state"], "failed")

    def test_chrome_rejects_arm64_and_non_debian_arch_names(self):
        for architecture in ("arm64", "aarch64", "x86_64", "i386", "unknown"):
            with self.subTest(architecture=architecture):
                self.assertEqual(self.run_request(["install-google-chrome"], architecture=architecture), 1)
                self.assertIn("amd64 only", self.events[-1]["message"])
        self.assertEqual(self.commands, [])

    def test_chrome_uses_private_official_package_workflow_and_refreshes_apt(self):
        downloads = []
        def download(path, emit, cancelled):
            downloads.append(path)
            self.assertEqual(Path(path).parent.stat().st_mode & 0o777, 0o700)
            Path(path).write_bytes(b"fixture, not a real package")
        def runner(command, emit):
            self.commands.append(command)
            if command[0] == "/usr/bin/dpkg-deb":
                return backend.CommandResult(0, "Package: google-chrome-stable\nArchitecture: amd64\n")
            return backend.CommandResult(0)
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(self.run_request(["install-google-chrome"], architecture="amd64", runner=runner,
                                              downloader=download, temporary_directory=root), 0)
        self.assertEqual(len(downloads), 1)
        self.assertFalse(Path(downloads[0]).exists())
        self.assertIn("update", self.commands[-2])
        self.assertEqual(self.commands[-1][-1], downloads[0])
        self.assertEqual(backend.CHROME_URL, "https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb")

    def test_chrome_wrong_package_never_reaches_apt(self):
        def download(path, emit, cancelled):
            Path(path).write_bytes(b"fake")
        def runner(command, emit):
            self.commands.append(command)
            return backend.CommandResult(0, "Package: unrelated\nArchitecture: amd64\n")
        self.assertEqual(self.run_request(["install-google-chrome"], architecture="amd64", runner=runner,
                                          downloader=download), 1)
        self.assertEqual(len(self.commands), 1)
        self.assertNotEqual(self.commands[0][0], "/usr/bin/apt-get")

    def test_flatpak_commands_are_user_scoped_and_allowlisted(self):
        for app in backend.APT_APPS.values():
            command = backend.flatpak_command("install", app.app_id)
            self.assertIn("--user", command)
            self.assertEqual(command[-2:], ["flathub", app.flatpak])
            self.assertNotIn("--no-gpg-verify", command)
        self.assertEqual(backend.flatpak_command("enable-flathub")[-1], backend.FLATHUB_REPO)
        for action, app in (("install", "chrome"), ("install", "org.fake.App"),
                            ("install", "--system"), ("remote-modify", None)):
            with self.assertRaises(backend.InstallError):
                backend.flatpak_command(action, app)

    def test_official_download_rejects_non_google_or_non_https_redirect(self):
        import urllib.request
        handler = backend._GoogleRedirect()
        request = urllib.request.Request(backend.CHROME_URL)
        for url in ("http://dl.google.com/app.deb", "https://example.com/app.deb",
                    "https://dl.google.com:444/app.deb"):
            with self.assertRaises(backend.InstallError):
                handler.redirect_request(request, None, 302, "Found", {}, url)


try:
    from PyQt5.QtCore import QEventLoop, QProcess, QTimer
    from PyQt5.QtWidgets import QApplication
    ui = importlib.import_module("originos.software_center")
except ImportError:
    ui = None


@unittest.skipIf(ui is None, "PyQt5 is not available in this interpreter")
class SoftwareCenterWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.check_patch = patch.object(ui.SoftwareCenterWindow, "_check_installed")
        self.check_patch.start()
        self.addCleanup(self.check_patch.stop)
        self.catalog_patch = patch.object(ui.SoftwareCenterWindow, "_load_catalog")
        self.catalog_patch.start()
        self.addCleanup(self.catalog_patch.stop)
        self.helper_patch = patch.object(ui, "_helper_available", return_value=True)
        self.helper_patch.start()
        self.addCleanup(self.helper_patch.stop)
        self.window = ui.SoftwareCenterWindow()
        self.addCleanup(self.window.close)
        self.window.source.setCurrentIndex(0)
        self.window._checked({"architecture": "amd64", "apt": {"vlc"}, "flatpak_apps": set(),
                              "flatpak": False, "flathub": "missing", "error": ""})

    def pump_until_finished(self):
        loop = QEventLoop()
        self.window._process.finished.connect(loop.quit)
        QTimer.singleShot(4000, loop.quit)
        loop.exec_()
        self.assertIsNone(self.window._process)

    def test_installed_state_architecture_and_optional_flatpak(self):
        self.assertEqual(self.window._rows["vlc"][1].text(), "Installed")
        self.assertFalse(self.window._rows["vlc"][1].isEnabled())
        self.assertTrue(self.window._rows["gimp"][1].isEnabled())
        self.window._state["architecture"] = "arm64"
        self.window._refresh_rows()
        self.assertEqual(self.window._rows["chrome"][1].text(), "amd64 only")
        self.window.source.setCurrentIndex(1)
        self.assertIn("not installed", self.window.source_info.text())
        self.assertFalse(self.window._rows["gimp"][1].isEnabled())

    def test_existing_nonofficial_flathub_is_never_silently_replaced(self):
        self.window._state.update(flatpak=True, flathub="different-url")
        self.window.source.setCurrentIndex(1)
        self.assertIn("different address", self.window.source_info.text())
        self.assertFalse(self.window.flathub_button.isVisible())
        self.assertFalse(self.window._rows["gimp"][1].isEnabled())

    def test_qprocess_progress_and_failure_keep_interface_responsive(self):
        code = ("import json,time; print(json.dumps({'type':'progress','phase':'refresh','message':'Checking fixture'}),flush=True); "
                "time.sleep(0.15); print(json.dumps({'type':'result','ok':False,'state':'failed','message':'Fixture offline'}),flush=True); exit(1)")
        pulses = []
        self.window._start([sys.executable, "-c", code], "apt", "gimp", "Starting fixture")
        QTimer.singleShot(25, lambda: pulses.append(True))
        self.pump_until_finished()
        self.assertTrue(pulses)
        self.assertIn("Fixture offline", self.window.status.text())
        self.assertEqual(self.window.progress.value(), 0)

    def test_authorization_cancel_has_clear_outcome(self):
        self.window._start([sys.executable, "-c", "exit(126)"], "apt", "gimp", "Waiting")
        self.pump_until_finished()
        self.assertIn("cancelled", self.window.status.text())

    def test_failed_process_start_is_clear_and_recovers_buttons(self):
        self.window._start(["/nonexistent/solaros-fixture"], "apt", "gimp", "Starting")
        loop = QEventLoop()
        QTimer.singleShot(100, loop.quit)
        loop.exec_()
        self.assertIsNone(self.window._process)
        self.assertIn("could not start", self.window.status.text())
        self.assertTrue(self.window._rows["gimp"][1].isEnabled())


if __name__ == "__main__":
    unittest.main()
