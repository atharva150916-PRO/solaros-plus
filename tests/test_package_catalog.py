"""Catalogue operations use fixtures or isolated APT simulations, never host changes."""
from contextlib import contextmanager
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "rootfs/usr/lib/originos"))
from originos import apps_backend as backend
from originos import package_catalog as catalog


@contextmanager
def no_lock():
    yield


def package(name="vlc", **kwargs):
    return catalog.Package(name, "2.0-1", "amd64", "Video player", "A video player.", **kwargs)


class CatalogTests(unittest.TestCase):
    def test_search_and_pagination_count_real_packages_and_include_tools_and_libraries(self):
        packages = tuple(package("package-%03d" % n, installed_version="1.0" if n % 2 else "")
                         for n in range(137))
        snapshot = catalog.Catalog("amd64", packages)
        rows, total, page = catalog.search_catalog(snapshot, "video", 2)
        self.assertEqual((len(rows), total, page), (37, 137, 2))
        rows, total, page = catalog.search_catalog(snapshot, "package-136 video", 100)
        self.assertEqual((rows[0].name, total, page), ("package-136", 1, 0))
        self.assertEqual(catalog.search_catalog(snapshot, installed_only=True)[1], 68)
        self.assertEqual(catalog.search_catalog(snapshot, "missing")[1], 0)

    def test_only_trusted_debian_native_or_all_candidates_are_listed(self):
        def item(name, arch="amd64", trusted=True, origin="Debian", essential=False):
            version = SimpleNamespace(architecture=arch, version="2.0-1", summary="Test",
                                      description="Full description", section="utils", priority="optional",
                                      origins=[SimpleNamespace(trusted=trusted, origin=origin)], record={})
            return SimpleNamespace(name=name, candidate=version, essential=essential,
                                   installed=SimpleNamespace(version="1.0-1") if essential else None)
        fake_apt = SimpleNamespace(Cache=lambda: [item("native"), item("shared", "all"),
                                                   item("foreign", "arm64"), item("unsigned", trusted=False),
                                                   item("third-party", origin="Unknown"),
                                                   item("system", essential=True)])
        fake_pkg = SimpleNamespace(config=SimpleNamespace(find=lambda key: "amd64"))
        with patch.dict(sys.modules, {"apt": fake_apt, "apt_pkg": fake_pkg}), patch.object(catalog, "verify_sources"), patch.object(catalog, "indexes_stale", return_value=False):
            snapshot = catalog.load_catalog()
        self.assertEqual([p.name for p in snapshot.packages], ["native", "shared", "system"])
        self.assertTrue(snapshot.by_name()["system"].essential)
        self.assertTrue(snapshot.by_name()["system"].installed)

    def test_missing_and_old_release_metadata_needs_a_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertTrue(catalog.indexes_stale(directory, now=200000))
            release = Path(directory) / "debian_InRelease"
            release.write_text("fixture")
            os.utime(release, (199999, 199999))
            self.assertFalse(catalog.indexes_stale(directory, now=200000))
            self.assertTrue(catalog.indexes_stale(directory, now=300000))


class CatalogOperationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = catalog.Catalog("amd64", (package(), package("libvideo", installed_version="1.0-1")))
        self.events = []
        self.commands = []
        self.simulation = ("Inst libvideo [1.0-1] (2.0-1 Debian:13/stable [amd64]) [vlc:amd64 ]\n"
                           "Inst vlc (2.0-1 Debian:13/stable [amd64]) []\n")

    def runner(self, command, emit):
        self.commands.append(command)
        return backend.CommandResult(0, self.simulation if "--simulate" in command else "")

    def run_request(self, arguments, **kwargs):
        return backend.run_request(arguments, runner=kwargs.pop("runner", self.runner),
                                   emit=self.events.append, catalog_loader=lambda: self.snapshot,
                                   lock_factory=no_lock, source_checker=kwargs.pop("source_checker", lambda: None), **kwargs)

    def test_signature_bypass_source_is_rejected_before_refresh_or_install(self):
        def reject():
            raise catalog.CatalogError("An update source bypasses signature verification.")
        self.assertEqual(self.run_request(["plan-install", "vlc"], source_checker=reject), 1)
        self.assertIn("signature", self.events[-1]["message"])
        self.assertFalse(self.commands)

    def test_general_operations_reject_options_patterns_versions_paths_uris_and_extra_arguments(self):
        for value in ("-y", "--allow-unauthenticated", "vlc;id", "vlc=2", "vlc*", "vlc/unstable",
                      "../vlc", "/tmp/a.deb", "https://x/a.deb", "vlc\nother", "vlc:arm64:amd64"):
            with self.subTest(value=value):
                self.assertEqual(self.run_request(["plan-install", value]), 1)
        self.assertFalse(self.commands)
        for arguments in (["refresh-catalog", "anything"], ["plan-install", "vlc", "gimp"],
                          ["install-package", "vlc", "2.0-1", "not-a-digest"]):
            self.assertEqual(self.run_request(arguments), 1)

    def test_foreign_architecture_and_unsigned_or_unknown_package_never_reach_simulation(self):
        for value in ("vlc:arm64", "unavailable"):
            with self.subTest(value=value):
                self.commands.clear()
                self.assertEqual(self.run_request(["plan-install", value]), 1)
                self.assertFalse(any("--simulate" in command for command in self.commands))

    def test_plan_then_confirmation_rechecks_exact_dependencies_and_uses_no_remove(self):
        self.assertEqual(self.run_request(["plan-install", "vlc:amd64"]), 0)
        plan = self.events[-1]["plan"]
        self.assertEqual(len(plan["changes"]), 2)
        self.assertFalse(any("--assume-yes" in command for command in self.commands))
        self.assertEqual(self.run_request(["install-package", "vlc", plan["version"], plan["digest"]]), 0)
        install = self.commands[-1]
        self.assertEqual(install[-1], "vlc=2.0-1")
        self.assertIn("--no-remove", install)
        self.assertIn("APT::Get::AllowUnauthenticated=false", install)
        self.assertIn("Acquire::AllowInsecureRepositories=false", self.commands[0])
        self.assertEqual(self.events[-1]["state"], "installed")

    def test_changed_plan_cannot_be_committed(self):
        self.assertEqual(self.run_request(["plan-install", "vlc"]), 0)
        plan = self.events[-1]["plan"]
        self.simulation = "Inst vlc (2.0-1 Debian:13/stable [amd64])\n"
        self.assertEqual(self.run_request(["install-package", "vlc", plan["version"], plan["digest"]]), 1)
        self.assertIn("plan changed", self.events[-1]["message"])
        self.assertFalse(any("--assume-yes" in command for command in self.commands))

    def test_untrusted_dependency_removal_malformed_annotation_and_duplicate_plan_are_rejected(self):
        good = "Inst vlc (2.0-1 Debian:13/stable [amd64])"
        for output in ("Inst missing (2.0-1 Debian:13/stable [amd64])\n" + good,
                       "Remv libvideo [1.0-1]\n" + good, "Purg libvideo [1.0-1]\n" + good,
                       good + " [other;command]", good + "\n" + good,
                       "Inst vlc (2.0-1 Debian:13/stable) [amd64]", "Reading package lists…"):
            with self.subTest(output=output):
                self.simulation = output
                self.assertEqual(self.run_request(["plan-install", "vlc"]), 1)
        self.assertFalse(any("--assume-yes" in command for command in self.commands))

    def test_removal_protects_system_desktop_and_reverse_dependencies(self):
        for name, kwargs in (("systemd", {}), ("linux-image-test", {}), ("solaros-desktop", {}),
                             ("an-essential", {"essential": True}), ("a-required", {"priority": "required"})):
            self.snapshot = catalog.Catalog("amd64", (package(name, installed_version="1.0-1", **kwargs),))
            self.assertEqual(self.run_request(["plan-remove", name]), 1)
        self.snapshot = catalog.Catalog("amd64", (package(installed_version="1.0-1"),))
        self.simulation = "Remv vlc [1.0-1]\nRemv another-app [1.0-1]\n"
        self.assertEqual(self.run_request(["plan-remove", "vlc"]), 1)
        self.simulation = "Remv vlc [1.0-1]\n"
        self.assertEqual(self.run_request(["plan-remove", "vlc"]), 0)
        plan = self.events[-1]["plan"]
        self.assertEqual(self.run_request(["remove-package", "vlc", plan["version"], plan["digest"]]), 0)
        self.assertEqual(self.commands[-1], ["/usr/bin/dpkg", "--remove", "--", "vlc"])
        self.assertEqual(self.events[-1]["state"], "removed")

    def test_refresh_and_cancel_never_change_packages(self):
        self.assertEqual(self.run_request(["refresh-catalog"]), 0)
        self.assertEqual(self.events[-1]["state"], "catalog-refreshed")
        self.commands.clear()
        self.assertEqual(self.run_request(["plan-install", "vlc"], cancelled=lambda: True), 130)
        self.assertFalse(self.commands)


@unittest.skipUnless(shutil.which("apt-get") and shutil.which("dpkg-deb"), "APT tools unavailable")
class IsolatedAptTests(unittest.TestCase):
    def test_actual_dependency_plan_with_trixie_trailing_annotations(self):
        for arch in ("amd64", "arm64"):
            with self.subTest(architecture=arch), tempfile.TemporaryDirectory(prefix="catalog-apt-") as directory:
                root = Path(directory)
                debs = []
                for name, depends in (("catalog-library", ""), ("catalog-player", "Depends: catalog-library (= 2.0-1)\n")):
                    stage = root / name
                    control = stage / "DEBIAN"
                    control.mkdir(parents=True)
                    stage.chmod(0o755)
                    control.chmod(0o755)
                    (control / "control").write_text("Package: " + name + "\nVersion: 2.0-1\nArchitecture: " + arch +
                                                    "\nMaintainer: SolarOS test\n" + depends + "Description: catalogue test\n")
                    (control / "control").chmod(0o644)
                    deb = root / (name + ".deb")
                    subprocess.run(["dpkg-deb", "--build", str(stage), str(deb)], check=True, capture_output=True)
                    debs.append(str(deb))
                status = root / "status"
                status.write_text("Package: catalog-library\nStatus: install ok installed\nArchitecture: " + arch +
                                  "\nVersion: 1.0-1\nDescription: old library\n\n" +
                                  "Package: catalog-player\nStatus: install ok installed\nArchitecture: " + arch +
                                  "\nVersion: 1.0-1\nDepends: catalog-library (= 1.0-1)\nDescription: old app\n\n")
                lists = root / "lists"
                (lists / "partial").mkdir(parents=True)
                command = ["apt-get", "--simulate", "-o", "Debug::NoLocking=1", "-o", "APT::Architecture=" + arch,
                           "-o", "APT::Architectures::=" + arch, "-o", "Dir::State::status=" + str(status),
                           "-o", "Dir::State::lists=" + str(lists), "-o", "Dir::Etc::sourcelist=/dev/null",
                           "-o", "Dir::Etc::sourceparts=-", "-o", "Dir::Cache::pkgcache=",
                           "-o", "Dir::Cache::srcpkgcache=", "--no-install-recommends", "install"] + debs
                output = subprocess.check_output(command, text=True, env={**os.environ, "LC_ALL": "C", "LANG": "C"})
                snapshot = catalog.Catalog(arch, tuple(catalog.Package(name, "2.0-1", arch, installed_version="1.0-1")
                                                       for name in ("catalog-player", "catalog-library")))
                plan = backend.package_plan("install", "catalog-player", snapshot,
                                            lambda args, emit: backend.CommandResult(0, output), lambda event: None)
                self.assertEqual(len(plan["changes"]), 2, output)


try:
    from PyQt5.QtCore import QEventLoop, QTimer
    from PyQt5.QtWidgets import QApplication, QMessageBox
    from originos import software_center as ui
except ImportError:
    ui = None


@unittest.skipIf(ui is None, "PyQt5 unavailable")
class CatalogWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        for target in (patch.object(ui.SoftwareCenterWindow, "_check_installed"),
                       patch.object(ui.SoftwareCenterWindow, "_load_catalog"),
                       patch.object(ui, "_helper_available", return_value=True)):
            target.start()
            self.addCleanup(target.stop)
        self.window = ui.SoftwareCenterWindow()
        self.addCleanup(self.window.close)
        self.snapshot = catalog.Catalog("amd64", tuple(package("tool-%03d" % n, installed_version="1.0-1" if n == 0 else "")
                                                       for n in range(123)))

    def show_catalog(self):
        rows, total, page = catalog.search_catalog(self.snapshot)
        self.window._catalog_checked({"catalog": self.snapshot, "rows": rows, "total": total,
                                      "page": page, "query": "", "error": ""})

    def test_catalogue_has_actual_count_bounded_rows_descriptions_and_removal_state(self):
        self.show_catalog()
        self.assertEqual(self.window.catalog_table.rowCount(), 50)
        self.assertIn("123", self.window.catalog_info.text())
        self.assertTrue(self.window.catalog_next.isEnabled())
        self.window.catalog_table.selectRow(0)
        self.assertTrue(self.window.catalog_remove.isEnabled())
        self.assertEqual(self.window.catalog_install.text(), "Upgrade selected")
        self.window.catalog_table.selectRow(1)
        self.assertFalse(self.window.catalog_remove.isEnabled())
        self.assertIn("video player", self.window.catalog_description.text())

    def test_cancelled_plan_review_never_starts_package_changes(self):
        plan = {"operation": "install", "package": "tool-001", "version": "2.0-1", "digest": "0" * 64,
                "changes": [{"action": "install", "name": "tool-001", "old": "", "version": "2.0-1"}]}
        with patch.object(ui.QMessageBox, "exec_", return_value=QMessageBox.Cancel), patch.object(self.window, "_start") as start:
            self.window._confirm_package_plan(plan)
        start.assert_not_called()
        self.assertIn("cancelled", self.window.status.text())

    def test_catalogue_reader_does_not_block_the_gui(self):
        pulses, results = [], []
        def slow_load():
            time.sleep(0.12)
            return self.snapshot
        with patch.object(ui, "load_catalog", side_effect=slow_load):
            worker = ui._CatalogCheck(None, "", 0)
            worker.checked.connect(results.append)
            loop = QEventLoop()
            worker.finished.connect(loop.quit)
            QTimer.singleShot(20, lambda: pulses.append(True))
            QTimer.singleShot(3000, loop.quit)
            worker.start()
            loop.exec_()
            worker.wait(1000)
        self.assertTrue(pulses)
        self.assertEqual(results[0]["total"], 123)


if __name__ == "__main__":
    unittest.main()
