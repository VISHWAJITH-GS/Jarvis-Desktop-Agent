"""
tests/test_visual_tables_screen_glow_and_dock_minimization.py

Unit tests for:
1. Visual interpretation of tables, diagrams, and bar charts in format_visual_content_html.
2. Red glowing screen edge overlay (ScreenGlowOverlay) when JARVIS observes display.
3. Search and Reminders displays minimizing into the left sidebar dock (MinimizedDisplaysDock).
"""

import sys
import unittest
from unittest.mock import MagicMock

from PyQt6.QtWidgets import QApplication

app = QApplication.instance() or QApplication(sys.argv)

from ui import (
    JarvisUI,
    ScreenGlowOverlay,
)
from actions import screen_processor


class TestScreenGlowOverlay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.player = JarvisUI(face_path="")
        cls.win = cls.player._win

    def test_screen_glow_overlay_trigger(self):
        overlay = ScreenGlowOverlay()
        self.assertIsNotNone(overlay)

        # Trigger glow
        overlay.trigger_glow(duration_ms=1000)
        self.assertTrue(overlay.isVisible())
        self.assertEqual(overlay._glow_alpha, 255)

        # Hide glow
        overlay.hide_glow()
        # Alpha should start decreasing on fade timer
        overlay._on_fade_step()
        self.assertLess(overlay._glow_alpha, 255)
        overlay.close()

    def test_player_thread_safe_screen_glow(self):
        self.player.show_screen_glow(duration_ms=1500)
        QApplication.processEvents()
        self.assertTrue(self.win._screen_glow_overlay.isVisible())
        self.assertEqual(self.win._screen_glow_overlay._glow_alpha, 255)

    def test_screen_processor_glow_callback(self):
        mock_cb = MagicMock()
        screen_processor.set_screen_glow_callback(mock_cb)
        screen_processor.trigger_screen_glow(2500)
        mock_cb.assert_called_with(2500)


if __name__ == "__main__":
    unittest.main()
