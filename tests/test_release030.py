"""Check the integrated launchers and the two-archive download format."""
import sys,os,hashlib,subprocess,tempfile,unittest,zipfile
from pathlib import Path
from unittest.mock import patch
root=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root/'build'),str(root/'rootfs/usr/lib/originos')]
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PyQt5.QtWidgets import QApplication,QPushButton
from originos import desktop,tools_ui,system_monitor,__version__
from originos.patch_backend import Backend
import release030,bundles030

class ReleaseTests(unittest.TestCase):
    def test_version_and_optional_wine(self):
        self.assertEqual('0.3.0',__version__)
        self.assertEqual('0.3.0-3',release030.component().VERSION)
        self.assertFalse({'wine','wine32','wine64'} & set(release030.component().DEPENDENCIES.split(', ')))
        for arch in ('amd64','arm64'):
            line=f'Inst libqrencode4 (4.1.1-2 Debian:13/stable [{arch}])\nInst solaros-desktop [0.2.3+pro1] (0.3.0-3 local [all])'
            self.assertEqual(2,len(Backend()._validate_plan(line,release030.REVISION)))

    def test_discovery(self):
        app=QApplication.instance() or QApplication([])
        win=system_monitor.SystemMonitorWindow()
        names={info[0]:info[1] for info in desktop.visible_apps(False)}
        try:
            for k,(_,_,label,_) in tools_ui.TOOLS.items():
                self.assertEqual(names[k],label)
                self.assertTrue(any(b.text()==label for b in win.findChildren(QPushButton)))
                dialog=tools_ui.create_tool(k,win)
                dialog.close()
        finally:
            win.close()

    def test_both_download_zips_join_with_spaces(self):
        s=release030.load('split-023-proplus-release')
        s.VERSION=release030.VERSION
        for arch in ('amd64','arm64'):
            with self.subTest(arch=arch),tempfile.TemporaryDirectory(prefix='SolarOS downloads ') as td:
                d=Path(td)
                iso=d/s.iso_name(arch)
                iso.write_bytes(bytes(range(140)))
                iso.with_name(iso.name+'.sha256').write_text(s.digest(iso)+'  '+iso.name+'\n')
                s.split_release(arch,iso,d/s.VERSION/(arch+'-parts'),part_size=17)
                bundles030.bundle(arch,d)
                dest=d/'My downloads'
                for i in (1,2):
                    path=d/f'{iso.stem}-{i}-of-2.zip'
                    self.assertEqual(s.expected_checksum(path),s.digest(path))
                    with zipfile.ZipFile(path) as z:
                        self.assertIsNone(z.testzip())
                        z.extractall(dest)
                subprocess.run(['sh','join.sh'],cwd=dest,check=True,capture_output=True,timeout=10)
                self.assertEqual(iso.read_bytes(),(dest/iso.name).read_bytes())
