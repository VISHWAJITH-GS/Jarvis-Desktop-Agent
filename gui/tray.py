"""Qt System Tray integration for JARVIS (always executed on Qt main thread)."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import QApplication, QMenu, QSystemTrayIcon

_STATE_DOT_COLORS = {
    "LISTENING": "#ff1744",
    "SPEAKING": "#ffd700",
    "THINKING": "#38BDF8",
    "PROCESSING": "#38BDF8",
    "SLEEPING": "#64748b",
    "MUTED": "#ef4444",
    "PILOT": "#2ee59d",
}


class JarvisTrayIcon(QSystemTrayIcon):
    """Lightweight Windows/Desktop system tray icon with state dot and quick controls."""

    def __init__(
        self,
        *,
        assistant_name: str = "JARVIS",
        icon_path: Optional[Path] = None,
        on_toggle_notch: Optional[Callable[[], None]] = None,
        on_expand_notch: Optional[Callable[[], None]] = None,
        on_collapse_notch: Optional[Callable[[], None]] = None,
        on_toggle_mute: Optional[Callable[[], None]] = None,
        on_wake: Optional[Callable[[], None]] = None,
        on_interrupt: Optional[Callable[[], None]] = None,
        on_open_settings: Optional[Callable[[], None]] = None,
        on_toggle_pilot: Optional[Callable[[], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
        parent=None,
    ) -> None:
        self._assistant_name = assistant_name
        self._base_icon_path = icon_path or (Path(__file__).resolve().parent.parent / "config" / "jarvis.ico")
        self._state = "LISTENING"
        self._muted = False
        self._on_toggle_notch = on_toggle_notch

        super().__init__(self._render_icon("LISTENING", False), parent)
        self.setToolTip(f"{assistant_name} — Listening")

        menu = QMenu()
        self._act_show = QAction(f"Show / Expand {assistant_name}", menu)
        self._act_collapse = QAction("Collapse Notch", menu)
        self._act_mute = QAction("Mute (F4)", menu)
        self._act_mute.setCheckable(True)
        self._act_wake = QAction("Wake / Listen Now", menu)
        self._act_interrupt = QAction("Interrupt / Stop", menu)
        self._act_pilot = QAction("Toggle Pilot Pill", menu)
        self._act_settings = QAction("Settings & Providers", menu)
        self._act_quit = QAction(f"Quit {assistant_name}", menu)

        if on_expand_notch:
            self._act_show.triggered.connect(on_expand_notch)
        if on_collapse_notch:
            self._act_collapse.triggered.connect(on_collapse_notch)
        if on_toggle_mute:
            self._act_mute.triggered.connect(on_toggle_mute)
        if on_wake:
            self._act_wake.triggered.connect(on_wake)
        if on_interrupt:
            self._act_interrupt.triggered.connect(on_interrupt)
        if on_toggle_pilot:
            self._act_pilot.triggered.connect(on_toggle_pilot)
        if on_open_settings:
            self._act_settings.triggered.connect(on_open_settings)
        if on_quit:
            self._act_quit.triggered.connect(on_quit)

        menu.addAction(self._act_show)
        menu.addAction(self._act_collapse)
        menu.addSeparator()
        menu.addAction(self._act_mute)
        menu.addAction(self._act_wake)
        menu.addAction(self._act_interrupt)
        menu.addAction(self._act_pilot)
        menu.addSeparator()
        menu.addAction(self._act_settings)
        menu.addSeparator()
        menu.addAction(self._act_quit)

        self.setContextMenu(menu)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            if self._on_toggle_notch:
                self._on_toggle_notch()

    def _render_icon(self, state: str, muted: bool) -> QIcon:
        size = 32
        pm = QPixmap(size, size)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        if self._base_icon_path and self._base_icon_path.exists():
            base = QIcon(str(self._base_icon_path)).pixmap(size, size)
            if not base.isNull():
                p.drawPixmap(0, 0, base)
        else:
            p.setBrush(QColor("#111622"))
            p.setPen(QColor("#38BDF8"))
            p.drawEllipse(2, 2, size - 4, size - 4)

        key = "MUTED" if muted else str(state or "LISTENING").upper()
        dot_color = QColor(_STATE_DOT_COLORS.get(key, "#22c55e"))
        p.setBrush(dot_color)
        p.setPen(QColor("#0B0E14"))
        p.drawEllipse(size - 12, size - 12, 10, 10)
        p.end()
        return QIcon(pm)

    def set_state(self, state: str, muted: Optional[bool] = None) -> None:
        self._state = str(state or self._state).upper()
        if muted is not None:
            self._muted = bool(muted)
            self._act_mute.setChecked(self._muted)
        self.setIcon(self._render_icon(self._state, self._muted))
        label = "Muted" if self._muted else self._state.title()
        self.setToolTip(f"{self._assistant_name} — {label}")

    def notify(self, title: str, message: str, duration_ms: int = 3500) -> None:
        if QSystemTrayIcon.supportsMessages():
            self.showMessage(title, message, QSystemTrayIcon.MessageIcon.Information, duration_ms)


def create_tray_if_available(**kwargs) -> Optional[JarvisTrayIcon]:
    """Create and show JarvisTrayIcon only when a GUI tray is available (skips headless/offscreen)."""
    app = QApplication.instance()
    if app is None or app.platformName() == "offscreen":
        return None
    if not QSystemTrayIcon.isSystemTrayAvailable():
        return None
    tray = JarvisTrayIcon(**kwargs)
    tray.show()
    return tray


__all__ = ["JarvisTrayIcon", "create_tray_if_available"]
