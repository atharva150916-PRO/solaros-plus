"""Exercise comfort controls without changing the host display or swap settings."""
from datetime import datetime, timezone
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'rootfs/usr/lib/originos'))
from PyQt5.QtWidgets import QApplication
from originos import comfort, desktop_effects as fx, hotkeys, turbo_backend as turbo


class EffectsTests(unittest.TestCase):
    def test_schedule_boundaries(self):
        data={'mode':'schedule','start':1200,'end':420,'warmth':70}
        for h,value in [(0,70),(6,70),(7,0),(19,0),(20,70),(23,70)]:
            self.assertEqual(fx.warmth_now(data,datetime(2026,6,22,h)),value)
        self.assertEqual(fx.warmth_now(dict(data,end=1200),datetime.now()),0)
        self.assertEqual(fx.warmth_now({'mode':'on'},datetime.now()),45)
        self.assertEqual(fx.warmth_now({'mode':'on','warmth':'100'},datetime.now()),0)

    def test_local_sunset_poles_and_longitude(self):
        data={'mode':'sunset','latitude':0,'longitude':0}
        now=datetime(2026,6,21,12,tzinfo=timezone.utc)
        self.assertEqual(fx.warmth_now(data,now),0)
        self.assertEqual(fx.warmth_now(dict(data,longitude=180),now),45)
        self.assertEqual(fx.warmth_now(dict(data,latitude=87),now),0)
        self.assertEqual(fx.warmth_now(dict(data,latitude=-87),now),45)
        self.assertEqual(fx.warmth_now(dict(data,latitude='NaN'),now),0)
        self.assertEqual(fx.warmth_now(dict(data,longitude=181),now),0)

    def test_outputs_ignore_inactive_and_capture_initial_gamma(self):
        report="""eDP-1 connected primary 1080x810+0+0
        Gamma: 1.0:1.0:1.0
HDMI-2 connected 720x400-720+0
        Gamma: 2.0:1.0:1.0
HDMI-3 disconnected
        Gamma: 1.0:1.0:1.0
DP-1 connected (normal left)
"""
        outputs=fx.outputs(report)
        self.assertEqual(outputs,{'eDP-1':(1,1,1),'HDMI-2':(.5,1,1)})
        self.assertEqual(fx.gamma_args(outputs,100)[3],'1.00000:0.78000:0.45000')
        self.assertEqual(fx.gamma_args(outputs,0)[7],'0.50000:1.00000:1.00000')

    def test_child_apps_never_start_compositor(self):
        with patch.dict(os.environ,ORIGINOS_SESSION='1',SOLAROS_SESSION_PARENT='-1'),patch.object(fx,'DesktopEffects') as create:
            fx.start_effects(object(),None)
            create.assert_not_called()

    def test_qt_panel_uses_checked_input(self):
        app=QApplication.instance() or QApplication([])
        panel=comfort.ComfortPanel({})
        panel.mode.setCurrentIndex(panel.mode.findData('sunset'))
        panel.lat.setText('200')
        panel.lon.setText('70')
        with patch.object(comfort.common,'save_preferences') as save:
            panel.save()
            save.assert_not_called()
            panel.lat.setText('25.5')
            panel.save()
            self.assertEqual(save.call_args.args[0]['night_light']['latitude'],25.5)
        panel.close()
        app.processEvents()


class TurboTests(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        state=Path(temp.name)
        scope=patch.multiple(turbo,**{k:state/k for k in ('ENABLED','SWAPS','PRIOR','SWAPPINESS')})
        scope.start()
        self.addCleanup(scope.stop)
        turbo.SWAPPINESS.write_text('60')
        turbo.SWAPS.write_text('Filename Type Size Used Priority\n/dev/zram0 partition 2048 0 100\n')

    def test_reversible_across_service_restarts(self):
        turbo.change('on')
        turbo.change('on')
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),140)
        turbo.change('restore')
        self.assertTrue(turbo.ENABLED.exists())
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),60)
        turbo.change('refresh')
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),140)
        turbo.change('off')
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),60)
        self.assertFalse(turbo.ENABLED.exists())
        self.assertFalse(turbo.PRIOR.exists())

    def test_mixed_swap_does_not_change_value(self):
        turbo.SWAPS.write_text(turbo.SWAPS.read_text()+'/swapfile file 500 120 -1\n')
        turbo.change('on')
        self.assertTrue(turbo.ENABLED.exists())
        self.assertFalse(turbo.PRIOR.exists())
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),60)

    def test_manual_override_survives(self):
        turbo.change('on')
        turbo.SWAPPINESS.write_text('110')
        turbo.change('off')
        self.assertEqual(int(turbo.SWAPPINESS.read_text()),110)
        with self.assertRaises(ValueError):
            turbo.change('run')


class ShortcutTests(unittest.TestCase):
    source=(ROOT/'rootfs/usr/share/originos/defaults/originos-rc.xml').read_bytes()

    def test_change_and_remove_shortcut_preserving_existing_bindings(self):
        edited=hotkeys.edit(self.source,'File Agent','W-C-a')
        self.assertIn(b'W-C-a',edited)
        self.assertIn(b'ToggleShowDesktop',edited)
        self.assertNotIn(b'W-e',edited)
        self.assertNotIn(b'originos --app files',hotkeys.edit(edited,'File Agent',None))
        for key in ['A-F4','W-e','S-W-s','C-A-F5','a','W-a;test']:
            with self.subTest(key=key), self.assertRaises(ValueError):
                hotkeys.edit(self.source,'Settings',key)

    def test_changed_config_and_symlink_refused(self):
        with TemporaryDirectory() as tmp:
            target=Path(tmp)/'rc.xml'
            target.write_bytes(self.source)
            link=Path(tmp)/'link'
            link.symlink_to(target)
            for p in (target,link):
                with self.assertRaises(ValueError):
                    hotkeys.save(p,self.source+b' ','Settings','C-W-a')
            self.assertEqual(target.read_bytes(),self.source)
