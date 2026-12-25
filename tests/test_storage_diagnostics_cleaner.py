"""Offline disk, log and cache fixtures. No live package or filesystem changes."""
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'rootfs/usr/lib/originos'))
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PyQt5.QtWidgets import QApplication
from originos import cleaner_backend as cb, storage_backend as sb, diagnostics, cleaner, storage


def disk():
    return {'blockdevices':[dict(type='disk',kname='vda',size=1500,**{'maj:min':'252:0'},children=[
        dict(type='part',kname='vda1',label='EFI',fstype='vfat',parttype='0xef',size=300,**{'maj:min':'252:1'}),
        dict(type='part',kname='vda2',label='WindowsData',fstype='ntfs',size=600,**{'maj:min':'252:2'}),
        dict(type='part',kname='vda3',label='Linux',fstype='ext4',size=600,mountpoints=['/'],**{'maj:min':'252:3'})])]}


class Utilities(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_storage_tree(self):
        v = sb.inventory(disk(), lambda p: sb.Space(600,300,300))
        self.assertEqual(len(v),4)
        self.assertIn('EFI system',v[1].title)
        self.assertIn('Windows / data',v[2].title)
        self.assertIn('SolarOS+',v[3].title)
        self.assertEqual(v[3].space.available,300)
        w=storage.StorageDialog(auto_refresh=False)
        w.render(v)
        self.assertEqual(w.tree.topLevelItem(0).childCount(),3)
        self.assertTrue(w.whole.isEnabled())
        w.tree.setCurrentItem(w.tree.topLevelItem(0).child(1))
        self.assertTrue(w.single.isEnabled())
        self.assertTrue(w.inspect.isEnabled())
        w.close()

    def test_checks_are_read_only(self):
        v=sb.inventory(disk())
        self.assertIsNone(sb.fs_command(v[0]))
        self.assertIn('-n',sb.fs_command(v[1]))
        self.assertIn('-n',sb.fs_command(v[2]))
        self.assertIsNone(sb.fs_command(v[3]))
        self.assertIn('ro,nodev,nosuid,noexec',sb.udisks(v[1]))
        with self.assertRaises(ValueError):
            sb.udisks(v[3],True)
        with self.assertRaises(ValueError):
            sb.selected(v,'/dev/sda')
        self.assertIn('--cross-fs=no',sb.malware(v,v[0],True))
        with self.assertRaises(ValueError):
            sb.malware(v,v[1],False)

    def test_redaction_and_severity(self):
        row = diagnostics.parse(json.dumps(dict(PRIORITY='3', MESSAGE='error', __REALTIME_TIMESTAMP=10000000)), 'kernel')
        self.assertEqual(row[1],'Errors')
        self.assertEqual(diagnostics.parse('2026-12-23 15:22:11 warning foo','dpkg')[1],'Warnings')
        masked=diagnostics.mask('10.0.0.3 /home/person/logs user@example.org token=secret')
        for value in ('10.0.0.3','person','user@example.org','secret'):
            self.assertNotIn(value,masked)
        w = diagnostics.LogsDialog(auto_refresh=False)
        w.rows=[row]
        w.choose('Info')
        self.assertFalse(w.visible)
        w.choose('Errors')
        self.assertEqual(w.visible,[row])
        w.close()

    def test_private_exclusive_export(self):
        with TemporaryDirectory() as tmp:
            p=Path(tmp)/'export'
            diagnostics.export(p,'masked text')
            self.assertEqual(p.stat().st_mode&0o077,0)
            with self.assertRaises(FileExistsError):
                diagnostics.export(p,'replacement')

    def test_cache_rechecks_identity(self):
        if os.getuid()==0:
            self.skipTest('Personal preview runs as a regular user')
        with TemporaryDirectory() as tmp,patch.object(cb,'folders',return_value=[Path(tmp)]):
            name=Path(tmp)/('a'*32+'.png')
            other=Path(tmp)/'keep.txt'
            name.write_text('a')
            other.write_text('b')
            (Path(tmp)/('b'*32+'.png')).symlink_to(other)
            plan=cb.preview('thumbnails')
            self.assertEqual(plan['count'],1)
            name.write_text('updated version')
            with self.assertRaises(ValueError):
                cb.clean('thumbnails',plan['token'])
            self.assertTrue(name.exists())
            plan=cb.preview('thumbnails')
            cb.clean('thumbnails',plan['token'])
            self.assertTrue(other.exists())
            self.assertFalse(name.exists())

    def test_orphan_protections(self):
        self.assertEqual(cb.parse_orphans('Remv example [1]'),[('example','[1]')])
        for item in ('Remv solaros-desktop [1]','Remv --force [2]','Remv linux-image [1]','Inst package [1]'):
            with self.assertRaises(ValueError):
                cb.parse_orphans(item)
        w=cleaner.CleanerDialog(auto_refresh=False)
        w.loaded(0,json.dumps({k:dict(token='abc',size=4096,names=['test'],count=1) for k in cb.NAMES}))
        self.assertFalse(w.action.isEnabled())
        w.boxes['temp'].setChecked(True)
        self.assertTrue(w.action.isEnabled())
        w.close()
