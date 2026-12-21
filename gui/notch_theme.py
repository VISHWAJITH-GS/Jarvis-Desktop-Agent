"""
gui/notch_theme.py — Dynamic JARVIS theme tokens and crisp SVG icons for Notch UI.

All colors are derived exclusively from gui/theme.py (`C` palette) so HueWheel
retinting (`apply_ui_accent`) updates every painted element and stylesheet live.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict

from PyQt6.QtCore import QByteArray, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPixmap
from PyQt6.QtSvg import QSvgRenderer

from gui.theme import C


def _q(hex_or_col: str, alpha: int = 255) -> QColor:
    c = QColor(hex_or_col)
    c.setAlpha(max(0, min(255, int(alpha))))
    return c


def _mix(c1: QColor, c2: QColor, t: float, alpha: int | None = None) -> QColor:
    u = max(0.0, min(1.0, float(t)))
    r = int(round(c1.red() + (c2.red() - c1.red()) * u))
    g = int(round(c1.green() + (c2.green() - c1.green()) * u))
    b = int(round(c1.blue() + (c2.blue() - c1.blue()) * u))
    a = alpha if alpha is not None else int(round(c1.alpha() + (c2.alpha() - c1.alpha()) * u))
    return QColor(r, g, b, max(0, min(255, a)))


def _rgba_css(c: QColor, alpha: int | None = None) -> str:
    a = c.alpha() if alpha is None else max(0, min(255, int(alpha)))
    return f"rgba({c.red()}, {c.green()}, {c.blue()}, {a / 255.0:.3f})"


@dataclass(frozen=True)
class NotchPalette:
    bg: QColor
    bg_css: str
    shell_border: QColor
    shell_glow: QColor
    dock_bg: QColor
    dock_bg_css: str
    card: QColor
    card_css: str
    card_hover: QColor
    card_hover_css: str
    card_border: QColor
    card_border_css: str
    pill_bg: QColor
    pill_bg_css: str
    pill_active: QColor
    pill_active_css: str
    pill_active_fg: QColor
    pill_active_fg_hex: str
    track: QColor
    track_css: str
    accent: QColor
    accent_hex: str
    accent_dim: QColor
    accent_dim_hex: str
    accent_ghost: QColor
    accent_ghost_hex: str
    text: QColor
    text_hex: str
    text_dim: QColor
    text_dim_hex: str
    text_med: QColor
    text_med_hex: str
    divider: QColor
    divider_css: str
    green: QColor
    green_hex: str
    green_dim: QColor
    red: QColor
    red_hex: str
    warn: QColor
    warn_hex: str


_PALETTE_CACHE: tuple[tuple[str, ...], NotchPalette] | None = None


def notch_palette() -> NotchPalette:
    """Compute current Notch palette strictly from `gui.theme.C` (cached per palette tuple)."""
    global _PALETTE_CACHE
    key = (
        C.BG,
        C.DARK,
        C.PANEL,
        C.PANEL2,
        C.BORDER,
        C.BORDER_B,
        C.PRI,
        C.PRI_DIM,
        C.PRI_GHO,
        C.TEXT,
        C.TEXT_DIM,
        C.TEXT_MED,
        C.GREEN,
        C.GREEN_D,
        C.RED,
        C.ACC,
    )
    if _PALETTE_CACHE is not None and _PALETTE_CACHE[0] == key:
        return _PALETTE_CACHE[1]

    c_bg = _q(C.BG)
    c_dark = _q(C.DARK)
    c_panel = _q(C.PANEL)
    c_panel2 = _q(C.PANEL2)
    c_border = _q(C.BORDER)
    c_border_b = _q(C.BORDER_B)
    c_pri = _q(C.PRI)
    c_pri_dim = _q(C.PRI_DIM)
    c_pri_gho = _q(C.PRI_GHO)
    c_text = _q(C.TEXT)
    c_dim = _q(C.TEXT_DIM)
    c_med = _q(C.TEXT_MED)
    c_green = _q(C.GREEN)
    c_green_d = _q(C.GREEN_D)
    c_red = _q(C.RED)
    c_acc = _q(C.ACC)

    # HUD dark surface with subtle navy-cool depth shifted cleanly with C.BG / C.PANEL
    cool_depth = QColor(
        max(0, c_bg.red() // 2),
        max(0, (c_bg.green() + c_panel.green()) // 3 + 3),
        min(255, max(c_bg.blue(), c_panel.blue()) + 10),
        250,
    )
    shell_bg = _mix(c_bg, cool_depth, 0.55, alpha=248)
    dock_bg = _mix(c_dark, cool_depth, 0.35, alpha=232)
    card_col = _mix(c_panel, shell_bg, 0.35, alpha=215)
    card_hover_col = _mix(c_panel2, c_pri_gho, 0.35, alpha=232)
    card_border_col = _mix(c_border, c_border_b, 0.40, alpha=145)
    pill_bg_col = _mix(c_panel2, shell_bg, 0.40, alpha=210)
    track_col = _mix(c_pri_dim, shell_bg, 0.65, alpha=110)
    divider_col = _mix(c_border, c_border_b, 0.35, alpha=120)
    shell_border_col = _mix(c_border_b, c_pri, 0.32, alpha=150)

    # Ensure crisp dark glyph over accent-filled active pills
    lum = 0.299 * c_pri.red() + 0.587 * c_pri.green() + 0.114 * c_pri.blue()
    pill_fg = _q(C.DARK) if lum >= 92 else _q(C.WHITE)

    pal = NotchPalette(
        bg=shell_bg,
        bg_css=_rgba_css(shell_bg),
        shell_border=shell_border_col,
        shell_glow=_q(C.PRI, 95),
        dock_bg=dock_bg,
        dock_bg_css=_rgba_css(dock_bg),
        card=card_col,
        card_css=_rgba_css(card_col),
        card_hover=card_hover_col,
        card_hover_css=_rgba_css(card_hover_col),
        card_border=card_border_col,
        card_border_css=_rgba_css(card_border_col),
        pill_bg=pill_bg_col,
        pill_bg_css=_rgba_css(pill_bg_col),
        pill_active=_q(C.PRI, 255),
        pill_active_css=C.PRI,
        pill_active_fg=pill_fg,
        pill_active_fg_hex=pill_fg.name(),
        track=track_col,
        track_css=_rgba_css(track_col),
        accent=c_pri,
        accent_hex=C.PRI,
        accent_dim=c_pri_dim,
        accent_dim_hex=C.PRI_DIM,
        accent_ghost=c_pri_gho,
        accent_ghost_hex=C.PRI_GHO,
        text=c_text,
        text_hex=C.TEXT,
        text_dim=c_dim,
        text_dim_hex=C.TEXT_DIM,
        text_med=c_med,
        text_med_hex=C.TEXT_MED,
        divider=divider_col,
        divider_css=_rgba_css(divider_col),
        green=c_green,
        green_hex=C.GREEN,
        green_dim=c_green_d,
        red=c_red,
        red_hex=C.RED,
        warn=c_acc,
        warn_hex=C.ACC,
    )
    _PALETTE_CACHE = (key, pal)
    return pal


_SVG_ICONS: Dict[str, str] = {
    "home": '<path d="M3 10.5L12 3l9 7.5V20a1 1 0 0 1-1 1h-5.5v-6.5h-5V21H4a1 1 0 0 1-1-1z"/>',
    "system": '<rect x="5" y="5" width="14" height="14" rx="2"/><rect x="9" y="9" width="6" height="6" rx="0.5"/><line x1="9" y1="2" x2="9" y2="5"/><line x1="15" y1="2" x2="15" y2="5"/><line x1="9" y1="19" x2="9" y2="22"/><line x1="15" y1="19" x2="15" y2="22"/><line x1="2" y1="9" x2="5" y2="9"/><line x1="2" y1="15" x2="5" y2="15"/><line x1="19" y1="9" x2="22" y2="9"/><line x1="19" y1="15" x2="22" y2="15"/>',
    "note": '<path d="M6 3h12a2 2 0 0 1 2 2v9l-6 6H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2z"/><polyline points="14 20 14 14 20 14"/>',
    "checklist": '<rect x="4" y="4" width="16" height="16" rx="3"/><polyline points="8.5 12.2 11 14.7 15.8 9.6"/>',
    "timers": '<circle cx="12" cy="13" r="7.5"/><line x1="12" y1="13" x2="12" y2="9.2"/><line x1="9.5" y1="2.5" x2="14.5" y2="2.5"/><line x1="12" y1="2.5" x2="12" y2="5.5"/><line x1="17.5" y1="7" x2="19.2" y2="5.3"/>',
    "calendar": '<rect x="3" y="4.5" width="18" height="16.5" rx="2.5"/><line x1="8" y1="2.2" x2="8" y2="6"/><line x1="16" y1="2.2" x2="16" y2="6"/><line x1="3" y1="9.8" x2="21" y2="9.8"/><circle cx="8" cy="14" r="0.9" fill="{color}"/><circle cx="12" cy="14" r="0.9" fill="{color}"/><circle cx="16" cy="14" r="0.9" fill="{color}"/>',
    "clock": '<circle cx="12" cy="12" r="8.5"/><polyline points="12 7.5 12 12.2 15.2 14.2"/>',
    "links": '<path d="M10 13.5a4.2 4.2 0 0 0 6 0l2.8-2.8a4.2 4.2 0 0 0-6-6l-1.5 1.5"/><path d="M14 10.5a4.2 4.2 0 0 0-6 0l-2.8 2.8a4.2 4.2 0 0 0 6 6l1.5-1.5"/>',
    "screen_time": '<rect x="4" y="12" width="3.2" height="7" rx="1"/><rect x="10.4" y="6" width="3.2" height="13" rx="1"/><rect x="16.8" y="9.5" width="3.2" height="9.5" rx="1"/>',
    "media": '<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>',
    "skip_prev": '<polygon points="18.5 5.5 9.8 12 18.5 18.5" fill="{color}" stroke="none"/><rect x="5.6" y="5.5" width="2.4" height="13" rx="0.8" fill="{color}" stroke="none"/>',
    "plus": '<line x1="12" y1="5" x2="12" y2="19"/><line x1="5" y1="12" x2="19" y2="12"/>',
    "minus": '<line x1="5" y1="12" x2="19" y2="12"/>',
    "customize": '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    "pin": '<path d="M15 4v5l2 3v2H7v-2l2-3V4"/><line x1="6" y1="4" x2="18" y2="4"/><line x1="12" y1="14" x2="12" y2="21"/>',
    "settings": '<circle cx="12" cy="12" r="2.8"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>',
    "close": '<line x1="6" y1="6" x2="18" y2="18"/><line x1="18" y1="6" x2="6" y2="18"/>',
    "power": '<path d="M18.36 6.64a9 9 0 1 1-12.73 0"/><line x1="12" y1="2" x2="12" y2="12"/>',
    "battery": '<rect x="2" y="7" width="17" height="10" rx="2"/><line x1="21" y1="10.5" x2="21" y2="13.5"/>',
    "bolt": '<polygon points="13 2 5 13 11 13 10 22 19 10.5 13 10.5 13 2" fill="{color}" stroke="none"/>',
    "wifi": '<path d="M2.5 8.5a14 14 0 0 1 19 0"/><path d="M6 12a9 9 0 0 1 12 0"/><path d="M9.5 15.5a4.5 4.5 0 0 1 5 0"/><circle cx="12" cy="19" r="1.2" fill="{color}" stroke="none"/>',
    "volume": '<polygon points="4 9.5 8.5 9.5 13.5 5 13.5 19 8.5 14.5 4 14.5" fill="{color}" stroke="none"/><path d="M16.8 8.8a5 5 0 0 1 0 6.4"/><path d="M19.3 6.2a8.5 8.5 0 0 1 0 11.6"/>',
    "volume_mute": '<polygon points="4 9.5 8.5 9.5 13.5 5 13.5 19 8.5 14.5 4 14.5" fill="{color}" stroke="none"/><line x1="16.5" y1="9" x2="21.5" y2="15"/><line x1="21.5" y1="9" x2="16.5" y2="15"/>',
    "search": '<circle cx="10.5" cy="10.5" r="6.5"/><line x1="15.5" y1="15.5" x2="20.5" y2="20.5"/>',
    "back": '<line x1="19" y1="12" x2="5" y2="12"/><polyline points="11 6 5 12 11 18"/>',
    "trash": '<polyline points="4 7 20 7"/><path d="M10 4h4"/><path d="M6 7l1 13a1.5 1.5 0 0 0 1.5 1.5h7A1.5 1.5 0 0 0 17 20l1-13"/><line x1="10" y1="11" x2="10" y2="17"/><line x1="14" y1="11" x2="14" y2="17"/>',
    "hourglass": '<path d="M7 3h10"/><path d="M7 21h10"/><path d="M8 3v4l4 5-4 5v4"/><path d="M16 3v4l-4 5 4 5v4"/>',
    "stopwatch_tick": '<circle cx="12" cy="13" r="7.5"/><polyline points="12 9 12 13 15 11"/><line x1="9.5" y1="2.5" x2="14.5" y2="2.5"/>',
    "droplet": '<path d="M12 3.2C8.5 8 6 11.2 6 14.4a6 6 0 0 0 12 0C18 11.2 15.5 8 12 3.2z"/>',
    "reset": '<polyline points="3 4 3 10 9 10"/><path d="M5.5 14.5A7.5 7.5 0 1 0 6.8 6.8L3 10"/>',
    "pause": '<rect x="6.5" y="5" width="3.8" height="14" rx="1" fill="{color}" stroke="none"/><rect x="13.7" y="5" width="3.8" height="14" rx="1" fill="{color}" stroke="none"/>',
    "play": '<polygon points="7 4.8 19.2 12 7 19.2" fill="{color}" stroke="none"/>',
    "skip": '<polygon points="5.5 5.5 14.2 12 5.5 18.5" fill="{color}" stroke="none"/><rect x="16" y="5.5" width="2.4" height="13" rx="0.8" fill="{color}" stroke="none"/>',
    "chevron_left": '<polyline points="14.5 6 8.5 12 14.5 18"/>',
    "chevron_right": '<polyline points="9.5 6 15.5 12 9.5 18"/>',
    "more_h": '<circle cx="6.5" cy="12" r="1.4" fill="{color}" stroke="none"/><circle cx="12" cy="12" r="1.4" fill="{color}" stroke="none"/><circle cx="17.5" cy="12" r="1.4" fill="{color}" stroke="none"/>',
    "more_v": '<circle cx="12" cy="6.5" r="1.3" fill="{color}" stroke="none"/><circle cx="12" cy="12" r="1.3" fill="{color}" stroke="none"/><circle cx="12" cy="17.5" r="1.3" fill="{color}" stroke="none"/>',
    "refresh": '<polyline points="20 4 20 9.5 14.5 9.5"/><path d="M18.6 15A7.5 7.5 0 1 1 19 8.5L20 9.5"/>',
    "pencil": '<path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4z"/>',
    "check": '<polyline points="5 12.5 9.8 17 19 7"/>',
    "brand_google": '<path d="M20.2 12.2H12v3.3h4.8c-.6 2.5-2.6 4-4.8 4a6.5 6.5 0 1 1 4.4-11.3l2.4-2.4A10 10 0 1 0 12 22c5.4 0 9.2-3.8 9.2-9.2 0-.5 0-.6-.2-.6z"/>',
    "brand_youtube": '<rect x="3" y="6" width="18" height="12" rx="3.2"/><polygon points="10.2 9.2 15.8 12 10.2 14.8" fill="{color}" stroke="none"/>',
    "brand_github": '<path d="M9 19c-4 1.3-4-2-6-2.5M15 21v-3.5c0-1 .3-1.8-.8-2.2 2.8-.3 5.8-1.4 5.8-6a4.6 4.6 0 0 0-1.3-3.2 4.2 4.2 0 0 0-.1-3.2s-1-.3-3.3 1.2a11.3 11.3 0 0 0-6 0C6 2.6 5 2.9 5 2.9a4.2 4.2 0 0 0-.1 3.2A4.6 4.6 0 0 0 3.6 9.3c0 4.6 3 5.7 5.8 6-.6.5-.8 1.2-.8 2.2V21"/>',
    "brand_so": '<polyline points="6 14 6 19 18 19 18 14"/><line x1="8.5" y1="15.8" x2="15.5" y2="15.8"/><line x1="9" y1="12.6" x2="15.8" y2="14"/><line x1="10.3" y1="9.2" x2="16.5" y2="12"/><line x1="12.8" y1="5.8" x2="17.8" y2="10"/>',
    "brand_ai": '<polygon points="12 3 19.5 7.5 19.5 16.5 12 21 4.5 16.5 4.5 7.5"/><circle cx="12" cy="12" r="2.6"/>',
    "globe": '<circle cx="12" cy="12" r="8.5"/><ellipse cx="12" cy="12" rx="3.8" ry="8.5"/><line x1="3.8" y1="12" x2="20.2" y2="12"/>',
}

_ICON_CACHE: Dict[tuple[str, str, int, float], QIcon] = {}


def get_notch_icon(name: str, color: str, size: int = 16, stroke: float = 1.9) -> QIcon:
    """Render and cache a crisp SVG vector icon colored dynamically for the Notch."""
    key = (name, str(color), int(size), float(stroke))
    if key in _ICON_CACHE:
        return _ICON_CACHE[key]
    body = _SVG_ICONS.get(name) or _SVG_ICONS["globe"]
    rendered_body = body.replace("{color}", color)
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" '
        f'width="{size}" height="{size}" fill="none" stroke="{color}" '
        f'stroke-width="{stroke:.2f}" stroke-linecap="round" stroke-linejoin="round">'
        f"{rendered_body}</svg>"
    )
    renderer = QSvgRenderer(QByteArray(svg.encode("utf-8")))
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    p = QPainter(pix)
    if p.isActive():
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            renderer.render(p)
        finally:
            p.end()
    icon = QIcon(pix)
    if len(_ICON_CACHE) >= 256:
        _ICON_CACHE.clear()
    _ICON_CACHE[key] = icon
    return icon
