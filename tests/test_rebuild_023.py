"""Small image-rebuild fixtures; no root, containers, APT, or ISO builds."""
import hashlib
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("rebuild_023_image", ROOT / "build/rebuild-023-image.py")
image = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = image
SPEC.loader.exec_module(image)


class PartsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="solaros-image-fixture-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.parts = self.root / "parts"
        self.parts.mkdir()
        chunks = (b"first fixture block", b"second fixture block")
        self.content = b"".join(chunks)
        self.base = image.Base("fixture.iso", len(self.content), hashlib.sha256(self.content).hexdigest())
        self.lines = ["SOLAROS-ISO-PARTS 1", "ISO %s %d %s" %
                      (self.base.name, self.base.size, self.base.sha256)]
        for index, chunk in enumerate(chunks, 1):
            name = "fixture.iso.part%03d" % index
            (self.parts / name).write_bytes(chunk)
            self.lines.append("PART %s %d %s" % (name, len(chunk), hashlib.sha256(chunk).hexdigest()))
        self.manifest = self.parts / "fixture.manifest.txt"
        self.write_manifest()

    def write_manifest(self):
        self.manifest.write_text("\n".join(self.lines) + "\n")

    def test_streaming_join_and_verified_reuse(self):
        destination = self.root / "base.iso"
        self.assertEqual(image.reconstruct_base(self.base, self.parts, destination), destination)
        self.assertEqual(destination.read_bytes(), self.content)
        self.assertEqual(image.reconstruct_base(self.base, self.parts, destination), destination)
        self.assertFalse(destination.with_name(destination.name + ".building").exists())

    def test_corruption_leaves_no_completed_or_partial_iso(self):
        part = self.parts / "fixture.iso.part002"
        part.write_bytes(b"x" * part.stat().st_size)
        destination = self.root / "bad.iso"
        with self.assertRaisesRegex(RuntimeError, "SHA256 mismatch"):
            image.reconstruct_base(self.base, self.parts, destination)
        self.assertFalse(destination.exists())
        self.assertFalse(destination.with_name(destination.name + ".building").exists())

    def test_existing_wrong_iso_is_not_overwritten(self):
        destination = self.root / "existing.iso"
        destination.write_bytes(b"keep this file")
        with self.assertRaisesRegex(RuntimeError, "Baseline size/SHA256 mismatch"):
            image.reconstruct_base(self.base, self.parts, destination)
        self.assertEqual(destination.read_bytes(), b"keep this file")

    def test_manifest_rejects_traversal_noncontiguous_parts_and_wrong_identity(self):
        original = self.lines[:]
        for target, replacement in ((1, "ISO other.iso 1 " + "0" * 64),
                                     (2, self.lines[2].replace("fixture.iso.part001", "../escape")),
                                     (3, self.lines[3].replace("part002", "part003"))):
            self.lines = original[:]
            self.lines[target] = replacement
            self.write_manifest()
            with self.subTest(replacement=replacement), self.assertRaises(RuntimeError):
                image.read_parts_manifest(self.manifest, self.base)

    def test_part_symlink_is_refused(self):
        part = self.parts / "fixture.iso.part002"
        original = self.root / "outside-part"
        part.rename(original)
        part.symlink_to(original)
        with self.assertRaisesRegex(RuntimeError, "type/size mismatch"):
            image.reconstruct_base(self.base, self.parts, self.root / "joined.iso")

    def test_release_bases_are_pinned_to_the_actual_published_022_manifests(self):
        expected = {
            'amd64': (927531008, 'd4b61854b3fea478d3fb2f4b36b76b2e2a2b1a3e74c44653e57e8484df6c273f'),
            'arm64': (822018048, '841383ca781e5ce282b667a91220c9a851559748e27801779de46a51cebe1e4d'),
        }
        self.assertEqual(image.VERSION, '0.2.3')
        self.assertEqual(image.COMPONENT, 'solaros-desktop_0.2.3_all.deb')
        self.assertEqual(image.BASE_VERSION, '0.2.2')
        for arch, identity in expected.items():
            with self.subTest(arch=arch):
                base = image.BASES[arch]
                self.assertEqual((base.size, base.sha256), identity)
                self.assertEqual(base.name, 'SolarOS-Plus-0.2.2-preview-' + arch + '.iso')
                directory = image.baseline_parts(ROOT, arch)
                self.assertEqual(directory, ROOT / 'dist/0.2.2' / (arch + '-parts'))
                manifest = directory / (Path(base.name).stem + '.manifest.txt')
                if manifest.exists():
                    self.assertEqual(sum(part[1] for part in image.read_parts_manifest(manifest, base)), base.size)
        with self.assertRaises(ValueError):
            image.baseline_parts(ROOT, '../other')


class BootMappingTests(unittest.TestCase):
    def test_shared_live_paths_across_menu_entries(self):
        entry = "menuentry 'SolarOS' {\n linux /live/vmlinuz boot=live\n initrd /live/initrd.img\n}\n"
        self.assertEqual(image.iso_live_paths(entry + entry), ("/live/vmlinuz", "/live/initrd.img"))

    def test_unsafe_or_ambiguous_paths_are_rejected(self):
        for text in ("linux /live/../etc/passwd\ninitrd /live/initrd.img",
                     "linux /live/vmlinuz\ninitrd /live/a /live/b",
                     "linux /live/a\nlinux /live/b\ninitrd /live/initrd.img",
                     "linux relative\ninitrd /live/initrd.img"):
            with self.subTest(text=text), self.assertRaises(RuntimeError):
                image.iso_live_paths(text)

    def test_kernel_selection_pairs_version_architecture_and_modules(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / "boot").mkdir()
            for version in ("6.12.9-amd64", "6.12.115-amd64", "6.12.999-arm64"):
                (root / "boot" / ("vmlinuz-" + version)).write_bytes(b"kernel")
                (root / "boot" / ("initrd.img-" + version)).write_bytes(b"initrd")
                (root / "lib/modules" / version).mkdir(parents=True)
            version, kernel, initrd = image.latest_kernel(root, "amd64")
            self.assertEqual(version, "6.12.115-amd64")
            self.assertEqual(kernel.name, "vmlinuz-" + version)
            self.assertEqual(initrd.name, "initrd.img-" + version)
            initrd.unlink()
            self.assertEqual(image.latest_kernel(root, "amd64")[0], "6.12.9-amd64")

    def test_boot_platforms_and_guest_verifier_compile(self):
        report = "El Torito boot img : 1 BIOS y none\nEl Torito boot img : 2 UEFI y none\n"
        self.assertEqual(image.boot_platforms(report), {"BIOS", "UEFI"})
        compile(image.VERIFY, "target-verification", "exec")


class ServiceGuardTests(unittest.TestCase):
    def test_interrupted_guard_is_removed_and_original_is_restored(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            policy = root / "usr/sbin/policy-rc.d"
            policy.parent.mkdir(parents=True)
            backup = policy.with_name(policy.name + ".solaros-023-backup")
            backup.write_text("original service policy\n")
            policy.write_text(image.GUARD)
            image.restore_service_guard(root)
            self.assertEqual(policy.read_text(), "original service policy\n")
            self.assertFalse(backup.exists())
            image.restore_service_guard(root)
            self.assertEqual(policy.read_text(), "original service policy\n")

    def test_guard_without_an_original_does_not_ship(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            policy = root / "usr/sbin/policy-rc.d"
            policy.parent.mkdir(parents=True)
            policy.write_text(image.GUARD)
            image.restore_service_guard(root)
            self.assertFalse(policy.exists())


if __name__ == "__main__":
    unittest.main()
