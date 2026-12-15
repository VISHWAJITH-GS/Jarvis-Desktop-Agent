# gui/__init__.py — Jarvis Desktop Agent GUI package.
from __future__ import annotations

import importlib

from gui.theme import *
from gui.base import *
from gui.facade import JarvisUI
from gui.window import MainWindow

_LAZY_SUBMODULES = {
    "HudCanvas": "gui.hud",
    "HudConversationWidget": "gui.hud",
    "BottomChatDock": "gui.docks",
    "LeftSearchDock": "gui.docks",
    "ScreenGlowOverlay": "gui.overlays",
    "SlideDownAlert": "gui.overlays",
    "SetupOverlay": "gui.overlays",
    "CustomizeOverlay": "gui.overlays",
    "PluginManagerOverlay": "gui.overlays",
    "ConfirmBanner": "gui.overlays",
    "AudioDeviceOverlay": "gui.overlays",
    "MemoryOverlay": "gui.overlays",
    "ClipboardPanel": "gui.overlays",
    "ProvidersOverlay": "gui.providers_panel",
    "_ScrollSafeCombo": "gui.providers_panel",
    "PluginSettingsOverlay": "gui.settings_overlays",
    "PermissionsDrawerOverlay": "gui.settings_overlays",
    "PermissionsDrawer": "gui.settings_overlays",
    "RemoteKeyOverlay": "gui.settings_overlays",
    "format_visual_content_html": "gui.display_windows",
    "RemindersDisplayWindow": "gui.display_windows",
    "MemoryActionsDisplayWindow": "gui.display_windows",
    "TasksDisplayWindow": "gui.display_windows",
    "TodoListDisplayWindow": "gui.display_windows",
    "TelemetryDisplayWindow": "gui.telemetry_and_displays",
    "MasterTelemetryPanel": "gui.telemetry_and_displays",
    "ArmouryCrateTelemetryWidget": "gui.telemetry_and_displays",
    "MinimizedDisplayPill": "gui.telemetry_and_displays",
    "MinimizedDisplaysDock": "gui.telemetry_and_displays",
    "JarvisDisplayWindow": "gui.telemetry_and_displays",
    "MetricBar": "gui.widgets",
    "LogWidget": "gui.widgets",
    "FileDropZone": "gui.widgets",
    "get_uicon": "gui.icons_manager",
}


def __getattr__(name: str):
    mod_path = _LAZY_SUBMODULES.get(name)
    if mod_path:
        mod = importlib.import_module(mod_path)
        val = getattr(mod, name)
        globals()[name] = val
        return val
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "C",
    "apply_ui_accent",
    "DEFAULT_UI_COLOR",
    "COLOR_STATE_LISTENING",
    "COLOR_STATE_SPEAKING",
    "COLOR_STATE_THINKING",
    "COLOR_STATE_PROCESSING",
    "COLOR_BLUE_PRIMARY",
    "COLOR_BLUE_GLOW",
    "COLOR_BLUE_OUTER",
    "COLOR_BLUE_HIGHLIGHT",
    "_FramelessWindowResizeMixin",
    "_ResizeEdge",
    "_cursor_for_edge",
    "_detect_resize_edge",
    "_NO_SCROLLBAR_STYLE",
    "current_palette",
    "retheme_all_widgets",
    "qcol",
    "rgba",
    "keena_font",
    "MainWindow",
    "JarvisUI",
    "HudCanvas",
    "HudConversationWidget",
    "BottomChatDock",
    "LeftSearchDock",
    "ScreenGlowOverlay",
    "SlideDownAlert",
    "format_visual_content_html",
    "RemindersDisplayWindow",
    "MemoryActionsDisplayWindow",
    "TasksDisplayWindow",
    "TodoListDisplayWindow",
    "TelemetryDisplayWindow",
    "MasterTelemetryPanel",
    "ArmouryCrateTelemetryWidget",
    "MinimizedDisplayPill",
    "MinimizedDisplaysDock",
    "JarvisDisplayWindow",
    "MetricBar",
    "LogWidget",
    "FileDropZone",
    "SetupOverlay",
    "CustomizeOverlay",
    "PluginManagerOverlay",
    "ConfirmBanner",
    "AudioDeviceOverlay",
    "MemoryOverlay",
    "ProvidersOverlay",
    "ClipboardPanel",
    "PluginSettingsOverlay",
    "PermissionsDrawerOverlay",
    "PermissionsDrawer",
    "RemoteKeyOverlay",
    "format_visual_content_html",
    "_ScrollSafeCombo",
    "get_uicon",
]
