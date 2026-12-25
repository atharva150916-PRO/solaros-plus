"""Theme transitions must preserve user data and remain readable at all scales."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "rootfs/usr/lib/originos"))
from PyQt5.QtCore import QRectF
from PyQt5.QtGui import QImage, QPainter
from PyQt5.QtWidgets import QApplication, QLabel
from originos import common
from originos.space_wallpaper import paint_space


def contrast(first, second):
    def luminance(value):
        channels = [int(value[index:index + 2], 16) / 255 for index in (1, 3, 5)]
        channels = [channel / 12.92 if channel <= .04045 else ((channel + .055) / 1.055) ** 2.4 for channel in channels]
        return sum(channel * weight for channel, weight in zip(channels, (.2126, .7152, .0722)))
    light, dark = sorted((luminance(first), luminance(second)), reverse=True)
    return (light + .05) / (dark + .05)


class AppearanceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def tearDown(self):
        common.apply_style(self.app, {"theme": "deep-space", "accent": "blue"})

    def test_save_preserves_old_and_unknown_preferences_and_openbox_actions(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            config = directory / "preferences.json"
            config.write_text(json.dumps({"display_name": "Existing user", "wallpaper": "dawn", "future_preference": {"keep": True}}))
            rc = directory / "openbox-rc.xml"
            rc.write_text('<openbox_config xmlns="http://openbox.org/3.4/rc"><theme><name>SolarOS-Deep-Space</name></theme><keyboard><keybind key="W-e"><action name="Execute"><command>originos --app files</command></action></keybind></keyboard></openbox_config>')
            with patch.object(common, "CONFIG_DIR", directory), patch.object(common, "CONFIG_FILE", config), patch.dict(os.environ, {"ORIGINOS_SESSION": "0"}):
                result = common.save_preferences({"theme": "daylight-orbit", "accent": "mint"})
                self.assertEqual(result["display_name"], "Existing user")
                self.assertEqual(result["wallpaper"], "dawn")
                self.assertEqual(result["future_preference"], {"keep": True})
                self.assertEqual(common.load_preferences()["theme"], "daylight-orbit")
            namespace = {"ob": "http://openbox.org/3.4/rc"}
            tree = ET.parse(rc)
            self.assertEqual(tree.findtext("ob:theme/ob:name", namespaces=namespace), "SolarOS-Daylight-Orbit")
            self.assertEqual(tree.findtext("ob:keyboard/ob:keybind/ob:action/ob:command", namespaces=namespace), "originos --app files")

    def test_local_css_round_trip_uses_original_source(self):
        label = QLabel("A readable label")
        source = "color: #edf2fa; background: #182234; border: 1px solid #30405a;"
        common.set_style(label, source)
        dark = label.styleSheet()
        common.apply_style(self.app, {"theme": "daylight-orbit", "accent": "mint"})
        self.assertIn(common.COLORS["text"], label.styleSheet())
        self.assertIn(common.COLORS["panel"], label.styleSheet())
        self.assertNotEqual(dark, label.styleSheet())
        common.apply_style(self.app, {"theme": "deep-space", "accent": "blue"})
        self.assertEqual(dark, label.styleSheet())
        self.assertEqual(label.property("solarosStyleTemplate"), source)
        label.close()

    def test_themes_and_all_accents_have_readable_text(self):
        for _, theme in common.THEMES:
            accents = set()
            for _, accent in common.ACCENTS:
                with self.subTest(theme=theme, accent=accent):
                    common._set_colors({"theme": theme, "accent": accent})
                    accents.add(common.COLORS["accent"])
                    self.assertGreaterEqual(contrast(common.COLORS["text"], common.COLORS["panel"]), 4.5)
                    self.assertGreaterEqual(contrast(common.COLORS["muted"], common.COLORS["panel"]), 4.5)
                    self.assertGreaterEqual(contrast(common.COLORS["accent_text"], common.COLORS["accent"]), 4.5)
            self.assertEqual(len(accents), 4)

    def test_three_distinct_wallpapers_render_at_supported_scales(self):
        for light in (False, True):
            for scale in (1, 1.5, 2):
                images = []
                for _, wallpaper in common.WALLPAPERS:
                    image = QImage(round(360 * scale), round(220 * scale), QImage.Format_ARGB32)
                    image.fill(0)
                    painter = QPainter(image)
                    painter.scale(scale, scale)
                    paint_space(painter, QRectF(0, 0, 360, 220), wallpaper, light)
                    painter.end()
                    self.assertEqual(image.pixelColor(1, 1).alpha(), 255)
                    images.append(image)
                self.assertNotEqual(images[0], images[1])
                self.assertNotEqual(images[1], images[2])
                self.assertNotEqual(images[0], images[2])


if __name__ == "__main__":
    unittest.main()
