"""Run only rooted preinst copies and install state fixtures in temporary trees."""
import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class PreinstTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="solaros-preinst-tests-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.fake = self.root / "root"
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.write("etc/os-release", "ID=debian\nVERSION_ID=13\n")
        self.write("etc/hostname", "SolarOSPlus\n")
        self.write("proc/cmdline", "quiet\n")
        self.environment = {**os.environ, "PATH": str(self.bin) + ":/usr/bin:/bin",
                            "ORIGINOS_IMAGE_BUILD": "", "TEST_SOLAROS_RECORD": "installed 0.2.0"}
        query = self.bin / "dpkg-query"
        query.write_text('#!/bin/sh\nprintf "%s" "$TEST_SOLAROS_RECORD"\n')
        query.chmod(0o755)
        self.text = (ROOT / "packaging/preinst").read_text()
        for absolute in ("/etc/os-release", "/proc/cmdline", "/run/live/medium", "/lib/live/mount/medium",
                         "/usr/bin/originos-session", "/usr/lib/solaros-plus/solaros-patches-helper",
                         "/usr/lib/originos/originos/__init__.py", "/usr/share/xsessions/originos.desktop"):
            # Redirect filesystem arguments, retaining the desktop entry's
            # literal Exec path inside the grep expression.
            self.text = self.text.replace(" " + absolute, " " + str(self.fake) + absolute)
        self.preinst = self.root / "preinst"
        self.preinst.write_text(self.text)

    def write(self, relative, content):
        path = self.fake / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        return path

    def seed_payload(self):
        for relative in ("usr/bin/originos-session", "usr/lib/solaros-plus/solaros-patches-helper"):
            self.write(relative, "#!/bin/sh\nexit 0\n").chmod(0o755)
        self.write("usr/lib/originos/originos/__init__.py", '__version__ = "0.2.0"\n')
        self.write("usr/share/xsessions/originos.desktop", "[Desktop Entry]\nExec=/usr/bin/originos-session\nDesktopNames=SolarOS\n")

    def invoke(self, action="upgrade", old_version="0.2.0", **environment):
        return subprocess.run(["/bin/sh", str(self.preinst), action, old_version],
                              env={**self.environment, **environment}, capture_output=True,
                              text=True, timeout=10, check=False)

    def test_debian_branded_released_solaros_installation_is_accepted(self):
        self.seed_payload()
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_plain_debian_or_hostname_alone_is_refused(self):
        result = self.invoke()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("only for an installed SolarOS+ desktop", result.stderr)

    def test_missing_old_or_uninstalled_desktop_is_refused_even_with_markers(self):
        self.seed_payload()
        for record in ("", "config-files 0.2.0", "unpacked 0.2.0", "half-configured 0.2.0", "installed 0.1.2"):
            with self.subTest(record=record):
                self.assertNotEqual(self.invoke(TEST_SOLAROS_RECORD=record).returncode, 0)

    def test_half_installed_state_requires_matching_old_version_in_upgrade_hook(self):
        self.seed_payload()
        record = {"TEST_SOLAROS_RECORD": "half-installed 0.2.0"}
        self.assertEqual(self.invoke(**record).returncode, 0)
        self.assertNotEqual(self.invoke(action="install", **record).returncode, 0)
        self.assertNotEqual(self.invoke(old_version="0.1.2", **record).returncode, 0)

    def test_debian_exception_requires_actual_desktop_entry_and_helper(self):
        self.seed_payload()
        self.write("usr/share/xsessions/originos.desktop", "Exec=/usr/bin/other-session\nDesktopNames=SolarOS\n")
        self.assertNotEqual(self.invoke().returncode, 0)
        self.seed_payload()
        (self.fake / "usr/lib/solaros-plus/solaros-patches-helper").unlink()
        self.assertNotEqual(self.invoke().returncode, 0)

    def test_foreign_distribution_and_live_sessions_remain_refused(self):
        self.seed_payload()
        self.write("etc/os-release", "ID=ubuntu\nVERSION_ID=24.04\n")
        self.assertNotEqual(self.invoke().returncode, 0)
        self.write("etc/os-release", "ID=debian\nVERSION_ID=13\n")
        self.write("proc/cmdline", "quiet boot=live splash\n")
        self.assertIn("Install SolarOS to disk", self.invoke().stderr)
        self.write("proc/cmdline", "quiet\n")
        (self.fake / "run/live/medium").mkdir(parents=True)
        self.assertIn("live ISO session", self.invoke().stderr)

    def test_existing_branded_system_branches_keep_their_version_policy(self):
        self.write("etc/os-release", "ID=solaros\nVERSION_ID=0.2.0\n")
        self.assertEqual(self.invoke().returncode, 0)
        self.write("etc/os-release", "ID=originos\nVERSION_ID=0.1.1\n")
        self.assertEqual(self.invoke().returncode, 0)
        self.write("etc/os-release", "ID=originos\nVERSION_ID=0.1.0\n")
        self.assertNotEqual(self.invoke().returncode, 0)

    def test_actual_isolated_dpkg_upgrade_accepts_old_half_installed_package_in_preinst(self):
        self.seed_payload()
        observation = self.fake / "preinst-observation"
        for version in ("0.2.0", "0.2.0+gate-test"):
            stage = self.root / ("stage-" + version)
            control = stage / "DEBIAN"
            control.mkdir(parents=True)
            stage.chmod(0o755)
            control.chmod(0o755)
            (control / "control").write_text("Package: solaros-desktop\nVersion: " + version + "\nArchitecture: all\nMaintainer: Test <test@example.invalid>\nDescription: isolated preinst state fixture\n")
            (control / "control").chmod(0o644)
            if version != "0.2.0":
                script = self.text.replace("set -eu", "set -eu\ndpkg-query -W -f='${db:Status-Status} ${Version}' solaros-desktop > " + shlex.quote(str(observation)), 1)
                (control / "preinst").write_text(script)
                (control / "preinst").chmod(0o755)
            package = self.root / (version + ".deb")
            subprocess.run(["/usr/bin/dpkg-deb", "--root-owner-group", "--build", str(stage), str(package)], check=True, capture_output=True, text=True)
            result = subprocess.run(["/usr/bin/dpkg", "--root=" + str(self.fake), "--log=" + str(self.root / "dpkg.log"), "--force-not-root", "--force-script-chrootless", "--install", str(package)],
                                    env={**self.environment, "PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "DPKG_ADMINDIR": str(self.fake / "var/lib/dpkg")}, capture_output=True, text=True, timeout=15, check=False)
            self.assertEqual(result.returncode, 0, result.stderr + (observation.read_text() if observation.exists() else ""))
        self.assertEqual(observation.read_text(), "half-installed 0.2.0")


if __name__ == "__main__":
    unittest.main()
