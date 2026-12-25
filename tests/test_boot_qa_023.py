"""No VMs launched: inspect the planned 0.2.3 review and isolation rules."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'build/023-boot-qa/smoke.py'
spec = importlib.util.spec_from_file_location('boot_qa_023', SCRIPT)
qa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(qa)


class BootReviewTests(unittest.TestCase):
    def test_prepare_mode_launches_nothing_and_creates_no_output(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for arch in ('amd64', 'arm64'):
                result = subprocess.run([sys.executable, str(SCRIPT), '--arch', arch,
                                         '--iso', str(root / 'absent.iso'), '--sha256', '1' * 64,
                                         '--output', str(root / arch / 'evidence'),
                                         '--runtime', str(root / arch / 'runtime')],
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                plan = json.loads(result.stdout)
                self.assertEqual(plan['mode'], 'prepare_only')
                self.assertEqual(plan['expected_iso_sha256'], '1' * 64)
                self.assertIn('0.2.3-' + arch, ' '.join(plan['qemu']))
                self.assertFalse((root / arch).exists())

    def test_vm_has_readonly_iso_without_installed_disk_network_or_host_exports(self):
        for arch in ('amd64', 'arm64'):
            with self.subTest(arch=arch):
                args = SimpleNamespace(arch=arch, cpus=1, memory=2048,
                                       iso=Path('/fixture.iso'), runtime=Path('/ram/qa'),
                                       output=Path('/work/evidence'))
                command = qa.command(args, Path('/firmware-code'), Path('/ram/private-vars'))
                drives = [command[index + 1] for index, item in enumerate(command) if item == '-drive']
                iso = next(value for value in drives if '/fixture.iso' in value)
                self.assertIn('readonly=on', iso)
                self.assertIn('media=cdrom', iso)
                self.assertEqual(len(drives), 3)
                self.assertEqual(command[command.index('-nic') + 1], 'none')
                self.assertEqual(command[command.index('-display') + 1], 'none')
                self.assertNotIn('-virtfs', command)
                self.assertNotIn('-fsdev', command)
                self.assertNotIn('-enable-kvm', command)

    def test_pass_requires_explicit_desktop_and_component_evidence(self):
        source = SCRIPT.read_text()
        self.assertIn("'uefi_live_desktop_verified': False", source)
        self.assertIn("'component_version_verified': False", source)
        self.assertIn("instruction.get('desktop_verified') is True", source)
        self.assertIn("instruction.get('version_verified') is True", source)
        self.assertEqual(qa.HELPER, SCRIPT.with_name('qa_support.py'))


if __name__ == '__main__':
    unittest.main()
