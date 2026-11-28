import sys
import unittest
from unittest.mock import MagicMock, patch
from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QPixmap, QMouseEvent
from PyQt6.QtCore import Qt, QPointF, QEvent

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

        # Simulate clicking the center timer: must minimize JARVIS AND keep timer active
        hud._is_drag = False
        hud._press_pos = QPointF(hud.width() / 2.0, hud.height() * 0.34)
        rel = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            hud._press_pos,
            hud._press_pos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        hud.mouseReleaseEvent(rel)
        self.assertEqual(hud._center_mode, "timer")
        self.assertTrue(getattr(self.win, "_is_minimized_top", False))

        # Restore back to normal, then test MINI button click directly
        self.win.toggle_minimize_top(False)
        self.assertFalse(getattr(self.win, "_is_minimized_top", False))
        self.win._hud_mini_btn.click()
        self.assertTrue(getattr(self.win, "_is_minimized_top", False))
        self.assertEqual(hud._center_mode, "timer")

        # Mini mode rendering for timer and clock
        hud.set_mini_mode(True)
        hud.resize(80, 80)
        mini_pix = QPixmap(hud.size())
        hud.render(mini_pix)

        hud.show_clock(duration_sec=10, style="digital")
        hud.render(mini_pix)
        hud.set_clock_style("analog")
        hud.render(mini_pix)

        hud.set_mini_mode(False)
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
        self.assertIn("time=", res)
        mock_player.show_clock.assert_called_once()


if __name__ == "__main__":
    unittest.main()
