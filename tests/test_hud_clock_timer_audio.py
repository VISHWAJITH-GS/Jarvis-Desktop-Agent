import sys
import unittest
from unittest.mock import MagicMock, patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QPixmap

from ui import MainWindow
from actions.timers_stopwatch import timers_stopwatch

app = QApplication.instance() or QApplication(sys.argv)


class TestHudClockTimerAndAudio(unittest.TestCase):
    def setUp(self):
        self.win = MainWindow(face_path="")
        self.win.show()

    def tearDown(self):
        self.win.close()
        self.win.deleteLater()

    def test_hud_clock_digital_and_analog(self):
        hud = self.win.hud
        self.assertEqual(hud._center_mode, "reactor")

        # Show digital clock
        hud.show_clock(duration_sec=10, style="digital")
        self.assertEqual(hud._center_mode, "clock")
        self.assertEqual(hud.get_clock_style(), "digital")

        # Render to pixmap to ensure no QPainter errors
        pix = QPixmap(hud.size())
        hud.render(pix)

        # Switch to analog clock
        hud.set_clock_style("analog")
        self.assertEqual(hud.get_clock_style(), "analog")
        hud.render(pix)

        # Restore reactor
        hud.hide_center_overlay()
        self.assertEqual(hud._center_mode, "reactor")

    def test_hud_timer_overlay(self):
        hud = self.win.hud
        hud.show_timer(duration_sec=120.0, label="Coffee")
        self.assertEqual(hud._center_mode, "timer")
        self.assertIsNotNone(hud._timer_data)
        self.assertEqual(hud._timer_data["label"], "Coffee")

        pix = QPixmap(hud.size())
        hud.render(pix)

        hud.hide_center_overlay()
        self.assertEqual(hud._center_mode, "reactor")

    def test_audio_and_clock_settings_widgets(self):
        self.assertTrue(hasattr(self.win, "_combo_wake_mic"))
        self.assertTrue(hasattr(self.win, "_combo_conv_mic"))
        self.assertTrue(hasattr(self.win, "_combo_spk"))
        self.assertTrue(hasattr(self.win, "_combo_clock_style"))

    def test_timers_stopwatch_show_clock_action(self):
        mock_player = MagicMock()
        res = timers_stopwatch({"action": "show_clock"}, player=mock_player)
        self.assertIn("done", res)
        mock_player.show_clock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
