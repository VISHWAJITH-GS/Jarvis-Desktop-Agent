"""
ui/__init__.py — Jarvis UI package compatibility facade.
Exposes JarvisUI and lazily delegates GUI symbols to gui.* and ui.event_bus.
"""

from __future__ import annotations

import gui
from gui import JarvisUI, __all__ as _gui_all

__all__ = list(_gui_all) + ["UIEventBus", "get_ui_event_bus", "_ScrollSafeCombo"]


def __getattr__(name: str):
    if name in ("UIEventBus", "get_ui_event_bus"):
        from ui import event_bus
        val = getattr(event_bus, name)
        globals()[name] = val
        return val
    val = getattr(gui, name)
    globals()[name] = val
    return val
