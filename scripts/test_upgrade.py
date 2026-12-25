"""First-upgrade regression checks; APT and package installation are faked."""
import hashlib
import importlib.machinery
import importlib.util
from pathlib import Path
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
loader = importlib.machinery.SourceFileLoader("solaros_upgrade_installer", str(ROOT / "scripts/upgrade-solaros-plus"))
spec = importlib.util.spec_from_loader(loader.name, loader)
upgrade = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = upgrade
loader.exec_module(upgrade)
spec = importlib.util.spec_from_file_location("solaros_update_packager", ROOT / "build/package-update.py")
packager = importlib.util.module_from_spec(spec)
spec.loader.exec_module(packager)


class Commands:
    def __init__(self):
        self.commands = []
        self.modern = "0.1.2"
        self.modern_status = "installed"
        self.legacy = None
        self.architecture = "amd64"
        self.metadata = {"Package": "solaros-desktop", "Version": "0.2.3", "Architecture": "all"}
        self.plan = "Inst solaros-desktop [0.1.2] (0.2.3 local-deb [all])\n"
        self.update_code = 0
        self.install_code = 0

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        code, output = 0, ""
        if command[0] == "/usr/bin/dpkg":
            if "--compare-versions" in command:
                return subprocess.run(command, **kwargs)
            output = self.architecture + "\n"
        elif command[0] == "/usr/bin/dpkg-query":
            current = self.modern if command[-1] == "solaros-desktop" else self.legacy
            if current:
                status = self.modern_status if command[-1] == "solaros-desktop" else "installed"
                output = status + "\n" + current + "\n"
            else:
                code = 1
        elif command[0] == "/usr/bin/dpkg-deb":
            output = self.metadata[command[-1]] + "\n"
        elif command[0] == "/usr/bin/apt-get":
            if command[-1] == "update":
                code = self.update_code
            elif "--simulate" in command:
                output = self.plan
            else:
                code = self.install_code
                if not code:
                    self.modern = "0.2.3"
                    self.legacy = None
        else:
            raise AssertionError("Unexpected command " + repr(command))
        return subprocess.CompletedProcess(command, code, output, "")

    @property
    def installs(self):
        return [command for command in self.commands if command[0] == "/usr/bin/apt-get" and "--yes" in command]


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.os_release = self.directory / "os-release"
        self.os_release.write_text('ID=solaros\nVERSION_ID="0.1.2"\n')
        self.cmdline = self.directory / "cmdline"
        self.cmdline.write_text("quiet splash\n")
        self.runtime = upgrade.Runtime(
            os_release=self.os_release, cmdline=self.cmdline,
            live_dirs=(self.directory / "live",), temporary=self.directory,
            lock=self.directory / "upgrade.lock", session=self.directory / "originos-session",
            patches_helper=self.directory / "solaros-patches-helper",
            desktop_module=self.directory / "desktop-module.py",
            session_entry=self.directory / "originos.desktop")
        self.commands = Commands()
        self.installer = upgrade.Installer(runtime=self.runtime, runner=self.commands, owner_uid=os.getuid(), emit=lambda message: None)
        self.package = self.directory / upgrade.FILENAME
        self.package.write_bytes(b"fixture package; metadata queried using a fake")
        self.sha = self.package.with_name(self.package.name + ".sha256")
        self.sha.write_text(hashlib.sha256(self.package.read_bytes()).hexdigest() + "  " + self.package.name + "\n")

    def tearDown(self):
        self.temp.cleanup()

    def install(self):
        self.installer.install(self.package, caller_uid=os.getuid())

    def test_normal_upgrade_checks_integrity_then_uses_signed_apt_and_no_remove(self):
        self.install()
        self.assertEqual(len(self.commands.installs), 1)
        command = self.commands.installs[0]
        self.assertIn("--no-remove", command)
        self.assertIn("APT::Get::AllowUnauthenticated=false", command)
        self.assertIn("APT::Get::allow-Downgrades=false", command)
        self.assertNotEqual(command[-1], str(self.package))
        first_apt = next(i for i, value in enumerate(self.commands.commands) if value[0] == "/usr/bin/apt-get")
        self.assertEqual(self.commands.commands[first_apt - 1][-1], "Architecture")
        self.assertEqual(self.commands.commands[first_apt][-1], "update")
        self.assertEqual(self.commands.modern, "0.2.3")
        self.assertFalse(any("parted" in " ".join(value) or "mkfs" in " ".join(value) for value in self.commands.commands))

    def test_checksum_mismatch_prevents_apt_and_package_changes(self):
        self.package.write_bytes(b"changed bytes")
        with self.assertRaisesRegex(upgrade.UpgradeError, "SHA256"):
            self.install()
        self.assertFalse(any(value[0] == "/usr/bin/apt-get" for value in self.commands.commands))

    def test_metadata_must_match_package_name_version_and_all_architecture(self):
        for field, value in (("Package", "other"), ("Version", "9.0"), ("Architecture", "amd64")):
            with self.subTest(field=field):
                original = self.commands.metadata[field]
                self.commands.metadata[field] = value
                with self.assertRaisesRegex(upgrade.UpgradeError, "accepts only"):
                    self.install()
                self.commands.metadata[field] = original
        self.assertEqual(self.commands.installs, [])

    def test_live_iso_and_wrong_os_refused(self):
        self.cmdline.write_text("quiet boot=live splash")
        with self.assertRaisesRegex(upgrade.UpgradeError, "live ISO"):
            self.install()
        self.cmdline.write_text("quiet")
        self.os_release.write_text("ID=debian\nVERSION_ID=12\n")
        with self.assertRaisesRegex(upgrade.UpgradeError, "requires an installed"):
            self.install()
        self.assertEqual(self.commands.installs, [])

    def test_minimum_version_reinstall_and_downgrade_refused(self):
        for version in ("0.1.0", "0.2.3", "0.3.0"):
            self.commands.modern = version
            with self.subTest(version=version), self.assertRaises(upgrade.UpgradeError):
                self.install()
        self.assertEqual(self.commands.installs, [])

    def test_existing_0_2_0_through_0_2_2_desktops_can_upgrade_to_0_2_3(self):
        for previous in ("0.2.0", "0.2.1", "0.2.2"):
            with self.subTest(previous=previous):
                self.commands.modern = previous
                self.os_release.write_text(f'ID=solaros\nVERSION_ID="{previous}"\n')
                self.commands.plan = f"Inst solaros-desktop [{previous}] (0.2.3 local-deb [all])\n"
                before = len(self.commands.installs)
                self.install()
                self.assertEqual(self.commands.modern, "0.2.3")
                self.assertEqual(len(self.commands.installs), before + 1)
                self.assertIn("--no-remove", self.commands.installs[-1])

    def set_debian_solaros_markers(self):
        self.os_release.write_text('ID=debian\nVERSION_ID="13"\n')
        self.runtime.session.write_text("#!/bin/sh\nexport XDG_CURRENT_DESKTOP=SolarOS\n/usr/bin/originos\n")
        self.runtime.session.chmod(0o755)
        self.runtime.patches_helper.write_text("#!/bin/sh\nexec /usr/bin/python3 /usr/lib/solaros-plus/patches-helper.py\n")
        self.runtime.patches_helper.chmod(0o755)
        self.runtime.desktop_module.write_text('__version__ = "0.2.0"\n')
        self.runtime.session_entry.write_text("[Desktop Entry]\nName=SolarOS\nExec=/usr/bin/originos-session\nDesktopNames=SolarOS\n")

    def test_debian_id_on_authentic_0_2_0_plus_desktop_can_upgrade(self):
        self.set_debian_solaros_markers()
        self.commands.modern = "0.2.0"
        self.commands.plan = "Inst solaros-desktop [0.2.0] (0.2.3 local-deb [all])\n"
        self.install()
        self.assertEqual(self.commands.modern, "0.2.3")
        self.assertEqual(len(self.commands.installs), 1)

    def test_debian_id_0_2_1_desktop_and_semicolon_session_marker_can_upgrade(self):
        self.set_debian_solaros_markers()
        self.runtime.session_entry.write_text("[Desktop Entry]\nExec=/usr/bin/originos-session\nDesktopNames=SolarOS;\n")
        self.commands.modern = "0.2.1"
        self.commands.plan = "Inst solaros-desktop [0.2.1] (0.2.3 local-deb [all])\n"
        self.install()
        self.assertEqual(self.commands.modern, "0.2.3")
        self.assertEqual(len(self.commands.installs), 1)

    def test_plain_debian_remains_refused_despite_installed_package(self):
        self.os_release.write_text('ID=debian\nVERSION_ID="13"\n')
        self.commands.modern = "0.2.0"
        with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
            self.install()
        self.assertFalse(any(value[0] == "/usr/bin/apt-get" for value in self.commands.commands))

    def test_debian_branding_markers_require_actual_modern_0_2_0_package(self):
        self.set_debian_solaros_markers()
        for modern, legacy in ((None, None), (None, "0.2.0"), ("0.1.2", None)):
            with self.subTest(modern=modern, legacy=legacy):
                self.commands.modern, self.commands.legacy = modern, legacy
                with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
                    self.install()
        for status in ("unpacked", "half-configured", "config-files"):
            with self.subTest(status=status):
                self.commands.modern, self.commands.legacy = "0.2.0", None
                self.commands.modern_status = status
                with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
                    self.install()
        self.assertFalse(any(value[0] == "/usr/bin/apt-get" for value in self.commands.commands))
        self.assertEqual(self.commands.installs, [])

    def test_debian_branding_requires_all_session_paths_and_exact_desktop_content(self):
        for marker in ("session", "patches_helper", "desktop_module", "session_entry"):
            with self.subTest(missing=marker):
                self.set_debian_solaros_markers()
                self.commands.modern = "0.2.0"
                getattr(self.runtime, marker).unlink()
                with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
                    self.install()
        for contents in ("Exec=/usr/bin/other\nDesktopNames=SolarOS\n",
                         "Exec=/usr/bin/originos-session --other\nDesktopNames=SolarOS\n",
                         "Exec=/usr/bin/originos-session\nDesktopNames=Other\n"):
            with self.subTest(contents=contents):
                self.set_debian_solaros_markers()
                self.runtime.session_entry.write_text(contents)
                with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
                    self.install()
        for marker in ("session", "patches_helper"):
            with self.subTest(nonexecutable=marker):
                self.set_debian_solaros_markers()
                getattr(self.runtime, marker).chmod(0o644)
                with self.assertRaisesRegex(upgrade.UpgradeError, "Plain Debian"):
                    self.install()
        self.assertEqual(self.commands.installs, [])

    def test_authentic_debian_image_still_refuses_live_reinstall_and_downgrade(self):
        self.set_debian_solaros_markers()
        self.commands.modern = "0.2.0"
        self.cmdline.write_text("quiet boot=live splash")
        with self.assertRaisesRegex(upgrade.UpgradeError, "live ISO"):
            self.install()
        self.cmdline.write_text("quiet")
        live = self.runtime.live_dirs[0]
        live.mkdir()
        with self.assertRaisesRegex(upgrade.UpgradeError, "live ISO"):
            self.install()
        live.rmdir()
        for version in ("0.2.3", "0.3.0"):
            with self.subTest(version=version):
                self.commands.modern = version
                with self.assertRaisesRegex(upgrade.UpgradeError, "Downgrades and reinstalls"):
                    self.install()
        self.assertEqual(self.commands.installs, [])

    def test_arm64_component_path_is_allowed_without_claiming_iso_test(self):
        self.commands.architecture = "arm64"
        self.install()
        self.assertEqual(len(self.commands.installs), 1)

    def test_unknown_architecture_refused(self):
        self.commands.architecture = "riscv64"
        with self.assertRaisesRegex(upgrade.UpgradeError, "AMD64 and ARM64"):
            self.install()
        self.assertEqual(self.commands.installs, [])

    def test_exact_legacy_rename_allowed(self):
        self.commands.modern = None
        self.commands.legacy = "0.1.1"
        self.os_release.write_text("ID=originos\nVERSION_ID=0.1.1\n")
        self.commands.plan = "Remv originos-desktop [0.1.1]\nInst solaros-desktop (0.2.3 local-deb [all])\n"
        self.install()
        self.assertEqual(len(self.commands.installs), 1)
        self.assertNotIn("--no-remove", self.commands.installs[0])

    def test_other_removal_or_purge_refused_even_during_legacy_rename(self):
        self.commands.modern = None
        self.commands.legacy = "0.1.1"
        for extra in ("Remv network-manager [1.0]", "Purg originos-desktop [0.1.1]", "Remv originos-desktop [9.9]", "Remv originos-desktop [0.1.1]\nRemv originos-desktop [0.1.1]"):
            self.commands.plan = extra + "\nInst solaros-desktop (0.2.3 local-deb [all])\n"
            with self.subTest(extra=extra), self.assertRaises(upgrade.UpgradeError):
                self.install()
        self.assertEqual(self.commands.installs, [])

    def test_legacy_rename_accepts_only_structured_apt_summary(self):
        for suffix in (" []", " [solaros-desktop:all ]"):
            with self.subTest(suffix=suffix):
                plan = ("Remv originos-desktop [0.1.1]" + suffix + "\n"
                        "Inst solaros-desktop (" + upgrade.VERSION + " local-deb [all]) []\n")
                self.assertTrue(self.installer.validate_plan(plan, "0.1.1"))
        for suffix in (" [] extra", " [other/path]", " [] []", " (anything)"):
            with self.subTest(suffix=suffix), self.assertRaises(upgrade.UpgradeError):
                self.installer.validate_plan(
                    "Remv originos-desktop [0.1.1]" + suffix + "\n"
                    "Inst solaros-desktop (" + upgrade.VERSION + " local-deb [all])\n", "0.1.1")

    def test_dependency_downgrade_and_malformed_plan_refused(self):
        for line in ("Inst libexample [2.0] (1.0 Debian [amd64])", "Inst ??? unexpected", "Inst solaros-desktop (0.3.0 local-deb [all])"):
            self.commands.plan = line + "\nInst solaros-desktop (0.2.3 local-deb [all])\n"
            with self.subTest(line=line), self.assertRaises(upgrade.UpgradeError):
                self.install()
        self.assertEqual(self.commands.installs, [])

    def test_apt_refresh_failure_stops_before_install(self):
        self.commands.update_code = 100
        with self.assertRaisesRegex(upgrade.UpgradeError, "refresh all signed"):
            self.install()
        self.assertEqual(self.commands.installs, [])

    def test_failed_install_reports_partial_state(self):
        self.commands.install_code = 100
        with self.assertRaisesRegex(upgrade.UpgradeError, "partially installed"):
            self.install()
        self.assertEqual(len(self.commands.installs), 1)

    def test_symlink_package_and_checksum_refused(self):
        target = self.directory / "target.deb"
        self.package.rename(target)
        self.package.symlink_to(target)
        with self.assertRaises(OSError):
            self.install()
        self.package.unlink()
        target.rename(self.package)
        other = self.directory / "target.sha256"
        self.sha.rename(other)
        self.sha.symlink_to(other)
        with self.assertRaises(OSError):
            self.install()
        self.assertEqual(self.commands.installs, [])

    def test_nonroot_reexecs_fixed_python_through_pkexec(self):
        class Reexec(Exception): pass
        with patch.object(upgrade.os, "geteuid", return_value=1000), patch.object(upgrade.os, "execv", side_effect=Reexec) as execute:
            with self.assertRaises(Reexec):
                upgrade.main([str(self.package), "--interactive"])
        program, arguments = execute.call_args.args
        self.assertEqual(program, "/usr/bin/pkexec")
        self.assertEqual(arguments[:3], ["/usr/bin/pkexec", "/usr/bin/python3", "-I"])
        self.assertIn(str(self.package), arguments)


class PackagingTests(unittest.TestCase):
    def test_source_allowlist_excludes_private_iso_artifacts_and_cache(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for tree in packager.SOURCE_TREES:
                (root / tree).mkdir()
            for name in ("rootfs/app.py", "rootfs/cache.pyc", "rootfs/private/secret.txt", "scripts/private-key.pem", "docs/snapshot.iso", "tests/.env", "rootfs/__pycache__/cache.pyc", "scripts/launch", "build/build-updater-bridge.py", "build/package-gui-fixes.py", "docs/SolarOS-0.2.3-fixes-README.txt"):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("fixture")
            (root / "unlisted-secret.txt").write_text("excluded")
            files = packager.source_inputs(root)
            self.assertEqual(set(files), {"rootfs/app.py", "scripts/launch", "build/build-updater-bridge.py", "build/package-gui-fixes.py", "docs/SolarOS-0.2.3-fixes-README.txt"})
            archive = root / "fixture-source.zip"
            packager.write_archive(archive, "source", files)
            with packager.zipfile.ZipFile(archive) as source:
                self.assertEqual(set(source.namelist()), {"source/rootfs/app.py", "source/scripts/launch", "source/build/build-updater-bridge.py", "source/build/package-gui-fixes.py", "source/docs/SolarOS-0.2.3-fixes-README.txt"})
            with self.assertRaisesRegex(RuntimeError, "refusing to overwrite"):
                packager.write_archive(archive, "source", files)

    def test_source_symlink_cannot_escape_project(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            for tree in packager.SOURCE_TREES:
                (root / tree).mkdir()
            (root / "rootfs/link").symlink_to("/etc/passwd")
            with self.assertRaisesRegex(RuntimeError, "outside the project"):
                packager.source_inputs(root)

    def test_desktop_launcher_uses_argument_for_location_without_shell_interpolation(self):
        contents = (ROOT / "scripts/Upgrade-SolarOS-plus.desktop").read_text()
        self.assertIn("%k", contents)
        self.assertIn("sys.argv[1]", contents)
        self.assertIn("/usr/bin/python3", contents)
        self.assertNotIn("sh -c", contents)

    def test_desktop_launcher_resolves_its_adjacent_installer_even_with_spaces(self):
        line = next(line for line in (ROOT / "scripts/Upgrade-SolarOS-plus.desktop").read_text().splitlines() if line.startswith("Exec="))
        arguments = shlex.split(line.partition("=")[2])
        code = arguments[arguments.index("-c") + 1]
        with patch.object(sys, "argv", ["-c", "file:///tmp/upgrade%20folder/Upgrade-SolarOS-plus.desktop"]), patch.object(os, "execv") as execute:
            exec(compile(code, "desktop-launcher", "exec"), {})
        program, command = execute.call_args.args
        self.assertEqual(program, "/usr/bin/x-terminal-emulator")
        self.assertIn("/tmp/upgrade folder/upgrade-solaros-plus", command)
        self.assertEqual(command[-1], "--interactive")


if __name__ == "__main__":
    unittest.main()
