"""
main.py — Main entrypoint and composition layer for Jarvis Desktop Agent.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading

# ── 1. Configure runtime environment ─────────────────────────────────────────
from core.runtime_env import ensure_windows_subprocess_patch, ensure_utf8_console, startup_mark

ensure_windows_subprocess_patch()
ensure_utf8_console()

# ── 2. Platform hook registration (deferred until voice worker starts) ─────────
from core import platform_hooks
from ui import JarvisUI

_HOOKS_REGISTERED = False


def _register_runtime_hooks() -> None:
    global _HOOKS_REGISTERED
    if _HOOKS_REGISTERED:
        return
    _HOOKS_REGISTERED = True
    from actions.screen_processor import _capture_screen, _capture_screen_frame, set_screen_glow_callback
    from actions.system_monitor import SystemMonitor, get_system_status
    from actions.proactive import ProactiveEngine
    from actions.background_monitor import add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all
    from actions.web_search import _news as _fetch_news_sync

    platform_hooks.register_hook("capture_screen", _capture_screen)
    platform_hooks.register_hook("capture_screen_frame", _capture_screen_frame)
    platform_hooks.register_hook("set_screen_glow_callback", set_screen_glow_callback)
    platform_hooks.register_hook("get_system_status", get_system_status)
    platform_hooks.register_hook("SystemMonitor", SystemMonitor)
    platform_hooks.register_hook("ProactiveEngine", ProactiveEngine)
    platform_hooks.register_hook("add_monitor", add_monitor)
    platform_hooks.register_hook("remove_monitor", remove_monitor)
    platform_hooks.register_hook("list_monitors", list_monitors)
    platform_hooks.register_hook("monitor_check_all", monitor_check_all)
    platform_hooks.register_hook("fetch_news_sync", _fetch_news_sync)


def __getattr__(name: str):
    """Lazy re-exports for tests without paying import cost before UI appears."""
    if name in ("JarvisLive", "IDLE_SLEEP_TIMEOUT", "WAKE_SLEEP_TIMEOUT"):
        from core import live_session
        return getattr(live_session, name)
    if name == "TOOL_DECLARATIONS":
        from core.prompt_builder import TOOL_DECLARATIONS
        return TOOL_DECLARATIONS
    if name in ("get_input_device", "get_output_device"):
        from memory import config_manager
        return getattr(config_manager, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

__all__ = [
    "JarvisLive",
    "IDLE_SLEEP_TIMEOUT",
    "WAKE_SLEEP_TIMEOUT",
    "TOOL_DECLARATIONS",
    "get_input_device",
    "get_output_device",
    "main",
]


def main():
    """Main application entry point: creates UI, starts voice engine, runs Qt event loop."""
    ui = JarvisUI("face.png")
    startup_mark("UI shown")
    jarvis_holder: dict[str, object] = {"instance": None}

    def _shutdown_jarvis() -> None:
        platform_hooks.call_hook("cancel_pointer")
        ui._is_closed = True
        j = jarvis_holder.get("instance")
        if j is not None:
            try:
                j._closed = True
            except Exception:
                pass
            try:
                loop = getattr(j, "_loop", None)
                if loop is not None and not loop.is_closed():
                    loop.call_soon_threadsafe(loop.stop)
            except Exception:
                pass
            try:
                j.shutdown_listeners()
            except Exception:
                pass

    platform_hooks.register_hook("shutdown_jarvis", _shutdown_jarvis)

    def runner():
        # Prefetch PortAudio device list in parallel while API key & live_session load.
        threading.Thread(
            target=lambda: __import__("core.audio_devices", fromlist=["list_devices"]).list_devices("input"),
            daemon=True,
            name="audio-prefetch",
        ).start()
        ui.wait_for_api_key()
        startup_mark("API key ready")
        from core.live_session import JarvisLive
        startup_mark("live_session imported")
        jarvis = JarvisLive(ui)
        jarvis_holder["instance"] = jarvis
        platform_hooks.register_hook("request_session_reconnect", jarvis.request_reconnect)
        platform_hooks.register_hook("speak", jarvis.speak)
        try:
            asyncio.run(jarvis.run())
        except (KeyboardInterrupt, SystemExit, asyncio.CancelledError):
            print("\n🔴 Shutting down...")
        except Exception as e:
            if not getattr(ui, "_is_closed", False):
                print(f"\n[JARVIS] Session stopped: {e}")
        finally:
            jarvis.shutdown_listeners()

    threading.Thread(target=runner, daemon=True, name="jarvis-voice-worker").start()
    try:
        ui.root.mainloop()
    finally:
        _shutdown_jarvis()
        os._exit(0)


if __name__ == "__main__":
    main()
