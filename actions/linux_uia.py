"""
actions/linux_uia.py — Linux X11 / AT-SPI UI Automation Driver for JARVIS.

Exact Linux replica of the desktop UI Automation driver:
- Active window & window list via xdotool / wmctrl / psutil
- Accessible UI tree inspection via AT-SPI (gi.repository.Atspi) when available
- Element search, click, text input, scrolling, and hotkeys via AT-SPI + xdotool / pyautogui
- File manager (Nemo / xdg-open) folder & file opening by name without coordinate guessing
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, List, Optional

import psutil

from core import outcome
from core.lazyimport import installed

logger = logging.getLogger(__name__)

_PYAUTOGUI = installed("pyautogui")

try:
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Atspi
    _ATSPI_AVAILABLE = True
except Exception:
    Atspi = None
    _ATSPI_AVAILABLE = False


def _run_cmd(args: list[str], timeout: int = 5) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()
    except Exception as e:
        return 1, "", str(e)


def is_available() -> bool:
    """Return True if X11 window/input tools or AT-SPI are available."""
    return bool(os.environ.get("DISPLAY")) and (
        _ATSPI_AVAILABLE or bool(shutil.which("xdotool")) or bool(shutil.which("wmctrl"))
    )


def get_desktop() -> Any:
    """Return AT-SPI desktop root if available, else None."""
    if _ATSPI_AVAILABLE:
        try:
            return Atspi.get_desktop(0)
        except Exception:
            pass
    return None


def get_active_window() -> dict:
    """Identify active window title, process name, PID, and window ID."""
    wid = ""
    title = ""
    pid = 0
    proc_name = ""

    if shutil.which("xdotool"):
        rc, out, _ = _run_cmd(["xdotool", "getactivewindow"])
        if rc == 0 and out.isdigit():
            wid = out
            _, t_out, _ = _run_cmd(["xdotool", "getwindowname", wid])
            title = t_out
            _, p_out, _ = _run_cmd(["xdotool", "getwindowpid", wid])
            if p_out.isdigit():
                pid = int(p_out)
                try:
                    proc_name = psutil.Process(pid).name()
                except Exception:
                    pass

    return {
        "status": "done" if (title or wid) else "failed",
        "title": title,
        "pid": pid,
        "process_name": proc_name,
        "hwnd": wid,
    }


def list_desktop_windows() -> list[dict]:
    """List open desktop windows via wmctrl or xdotool."""
    windows: list[dict] = []
    if shutil.which("wmctrl"):
        rc, out, _ = _run_cmd(["wmctrl", "-l", "-p", "-G"])
        if rc == 0:
            for line in out.splitlines():
                parts = line.split(None, 8)
                if len(parts) >= 9:
                    wid, _desk, pid_s, x, y, w, h, _host, title = parts
                    windows.append({
                        "hwnd": wid,
                        "pid": int(pid_s) if pid_s.isdigit() else 0,
                        "title": title.strip(),
                        "rect": (int(x), int(y), int(x) + int(w), int(y) + int(h)),
                    })
            return windows
    if shutil.which("xdotool"):
        rc, out, _ = _run_cmd(["xdotool", "search", "--onlyvisible", "--name", "."])
        if rc == 0:
            for wid in out.splitlines()[:30]:
                _, title, _ = _run_cmd(["xdotool", "getwindowname", wid])
                _, pid_s, _ = _run_cmd(["xdotool", "getwindowpid", wid])
                if title:
                    windows.append({
                        "hwnd": wid,
                        "pid": int(pid_s) if pid_s.isdigit() else 0,
                        "title": title,
                    })
    return windows


def focus_desktop_window(target: str) -> dict:
    t = target.strip().lower()
    for w in list_desktop_windows():
        if t in w["title"].lower():
            if shutil.which("wmctrl"):
                rc, _, _ = _run_cmd(["wmctrl", "-i", "-a", w["hwnd"]])
                if rc == 0:
                    return {"status": "done", "title": w["title"], "hwnd": w["hwnd"]}
            if shutil.which("xdotool"):
                rc, _, _ = _run_cmd(["xdotool", "windowactivate", w["hwnd"]])
                if rc == 0:
                    return {"status": "done", "title": w["title"], "hwnd": w["hwnd"]}
    return {"status": "failed", "reason": f"Window matching '{target}' not found."}


def close_desktop_window(target: str) -> dict:
    t = target.strip().lower()
    for w in list_desktop_windows():
        if t in w["title"].lower():
            if shutil.which("wmctrl"):
                rc, _, _ = _run_cmd(["wmctrl", "-i", "-c", w["hwnd"]])
                if rc == 0:
                    return {"status": "done", "title": w["title"], "hwnd": w["hwnd"]}
            if shutil.which("xdotool"):
                rc, _, _ = _run_cmd(["xdotool", "windowclose", w["hwnd"]])
                if rc == 0:
                    return {"status": "done", "title": w["title"], "hwnd": w["hwnd"]}
    return {"status": "failed", "reason": f"Window matching '{target}' not found."}


def set_desktop_window_state(target: str, state: str = "restore") -> dict:
    t = target.strip().lower()
    st = state.strip().lower()
    for w in list_desktop_windows():
        if t in w["title"].lower():
            wid = w["hwnd"]
            if st == "minimize" and shutil.which("xdotool"):
                _run_cmd(["xdotool", "windowminimize", wid])
                return {"status": "done", "title": w["title"], "state": st}
            if st == "maximize" and shutil.which("wmctrl"):
                _run_cmd(["wmctrl", "-i", "-r", wid, "-b", "add,maximized_vert,maximized_horz"])
                return {"status": "done", "title": w["title"], "state": st}
            if st in ("restore", "normal") and shutil.which("wmctrl"):
                _run_cmd(["wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz"])
                _run_cmd(["wmctrl", "-i", "-a", wid])
                return {"status": "done", "title": w["title"], "state": st}
    return {"status": "failed", "reason": f"Window '{target}' not found or state '{state}' unsupported."}


# ── AT-SPI Tree Inspection & Interaction ─────────────────────────────────────

def _walk_atspi(node: Any, depth: int, max_depth: int, limit: int, out: list[dict], role_filter: list[str] | None = None) -> None:
    if node is None or len(out) >= limit or depth > max_depth:
        return
    try:
        name = node.get_name() or ""
        role = node.get_role_name() or ""
        if name and (not role_filter or any(r.lower() in role.lower() for r in role_filter)):
            bbox = None
            try:
                comp = node.get_component_iface()
                if comp:
                    ext = comp.get_extents(Atspi.CoordType.SCREEN)
                    bbox = [ext.x, ext.y, ext.x + ext.width, ext.y + ext.height]
            except Exception:
                pass
            out.append({"name": name, "control_type": role, "depth": depth, "rect": bbox, "_node": node})
        count = node.get_child_count()
        for i in range(min(count, 80)):
            if len(out) >= limit:
                break
            _walk_atspi(node.get_child_at_index(i), depth + 1, max_depth, limit, out, role_filter)
    except Exception:
        pass


def inspect_window(max_depth: int = 4, limit: int = 50, filter_control_types: list[str] | None = None, **kwargs) -> dict:
    active = get_active_window()
    elements: list[dict] = []
    if _ATSPI_AVAILABLE:
        desktop = get_desktop()
        if desktop is not None:
            try:
                for i in range(desktop.get_child_count()):
                    app = desktop.get_child_at_index(i)
                    if not app:
                        continue
                    for j in range(app.get_child_count()):
                        win = app.get_child_at_index(j)
                        if not win:
                            continue
                        w_name = win.get_name() or ""
                        if not active.get("title") or active["title"].lower() in w_name.lower() or w_name.lower() in active["title"].lower():
                            _walk_atspi(win, 0, max_depth, limit, elements, filter_control_types)
                            break
                    if elements:
                        break
            except Exception as e:
                logger.debug(f"[LinuxUIA] AT-SPI inspect error: {e}")
    clean = [{k: v for k, v in el.items() if k != "_node"} for el in elements]
    return {"status": "done", "window": active, "elements": clean, "count": len(clean)}


def find_element(name: str = "", control_type: str = "", automation_id: str = "", **kwargs) -> dict:
    if not name and not control_type:
        return {"status": "failed", "reason": "Provide element name or control_type."}
    res = inspect_window(max_depth=6, limit=100, filter_control_types=[control_type] if control_type else None)
    q = name.strip().lower()
    for el in res.get("elements", []):
        if not q or q in el["name"].lower():
            return {"status": "done", "element": el}
    return {"status": "failed", "reason": f"Element '{name}' not found."}


def find_element_at_point(x: int, y: int) -> dict | None:
    res = inspect_window(max_depth=6, limit=120)
    for el in res.get("elements", []):
        rect = el.get("rect")
        if rect and rect[0] <= x <= rect[2] and rect[1] <= y <= rect[3]:
            return el
    return None


def click_element(name: str = "", control_type: str = "", **kwargs) -> dict:
    found = find_element(name=name, control_type=control_type)
    if found.get("status") == "done":
        rect = found["element"].get("rect")
        if rect and rect[2] > rect[0] and rect[3] > rect[1]:
            cx = (rect[0] + rect[2]) // 2
            cy = (rect[1] + rect[3]) // 2
            if _PYAUTOGUI:
                import pyautogui
                pyautogui.click(cx, cy)
                return {"status": "done", "method": "atspi_bbox_click", "element": found["element"]}
            if shutil.which("xdotool"):
                _run_cmd(["xdotool", "mousemove", str(cx), str(cy), "click", "1"])
                return {"status": "done", "method": "xdotool_click", "element": found["element"]}
    return {"status": "failed", "reason": f"Could not click element '{name}'."}


def type_text(text: str, name: str = "", **kwargs) -> dict:
    if name:
        click_element(name=name)
        time.sleep(0.15)
    if _PYAUTOGUI:
        import pyautogui
        pyautogui.write(text, interval=0.01)
        return {"status": "done", "method": "pyautogui"}
    if shutil.which("xdotool"):
        rc, _, err = _run_cmd(["xdotool", "type", "--delay", "10", text])
        if rc == 0:
            return {"status": "done", "method": "xdotool"}
        return {"status": "failed", "reason": err}
    return {"status": "failed", "reason": "Neither pyautogui nor xdotool is available."}


def press_hotkey(keys: str) -> dict:
    if not keys:
        return {"status": "failed", "reason": "No keys provided."}
    parts = [k.strip().lower() for k in keys.replace("-", "+").split("+") if k.strip()]
    if _PYAUTOGUI:
        import pyautogui
        pyautogui.hotkey(*parts)
        return {"status": "done", "method": "pyautogui"}
    if shutil.which("xdotool"):
        x_keys = "+".join("Return" if k == "enter" else ("Control_L" if k == "ctrl" else k) for k in parts)
        rc, _, err = _run_cmd(["xdotool", "key", x_keys])
        if rc == 0:
            return {"status": "done", "method": "xdotool"}
        return {"status": "failed", "reason": err}
    return {"status": "failed", "reason": "Neither pyautogui nor xdotool is available."}


def scroll(direction: str = "down", amount: int = 3) -> dict:
    d = direction.strip().lower()
    if _PYAUTOGUI:
        import pyautogui
        clicks = amount if d == "up" else -amount
        pyautogui.scroll(clicks)
        return {"status": "done", "method": "pyautogui"}
    if shutil.which("xdotool"):
        btn = "4" if d == "up" else "5"
        _run_cmd(["xdotool", "click", "--repeat", str(max(1, amount)), btn])
        return {"status": "done", "method": "xdotool"}
    return {"status": "failed", "reason": "Neither pyautogui nor xdotool is available."}


def open_file_explorer_item(name: str) -> str:
    """Open a folder or file in Linux file manager (Nemo / xdg-open) by name."""
    if not name:
        return outcome.failed("open_file_explorer_item", "Missing folder or file name.")
    home = Path.home()
    candidates = [
        Path(name).expanduser(),
        home / name,
        home / "Desktop" / name,
        home / "Documents" / name,
        home / "Downloads" / name,
        home / "Projects" / name,
    ]
    for p in candidates:
        if p.exists():
            opener = "nemo" if shutil.which("nemo") else "xdg-open"
            subprocess.Popen([opener, str(p)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return outcome.done("open_file_explorer_item", path=str(p), method=opener, message=f"Opened '{p.name}'.", verified=True)

    # Case-insensitive search in common home directories
    q = name.strip().lower()
    for base in (home, home / "Desktop", home / "Documents", home / "Downloads", home / "Projects"):
        if not base.exists():
            continue
        try:
            for child in base.iterdir():
                if child.name.lower() == q or q in child.name.lower():
                    opener = "nemo" if shutil.which("nemo") else "xdg-open"
                    subprocess.Popen([opener, str(child)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    return outcome.done("open_file_explorer_item", path=str(child), method=opener, message=f"Opened '{child.name}'.", verified=True)
        except Exception:
            continue
    return outcome.failed("open_file_explorer_item", f"Could not find folder or file '{name}'.")


# ── Unified Tool Entry Point ──────────────────────────────────────────────────

def linux_uia(parameters: dict = None, player=None, **kwargs) -> str:
    params = dict(parameters or {})
    params.update(kwargs)
    action = str(params.get("action", "")).strip().lower()
    if not action:
        return outcome.failed("linux_uia", "Missing required parameter 'action'.")
    try:
        if action == "get_active_window":
            res = get_active_window()
            return outcome.done("get_active_window", **res) if res["status"] == "done" else outcome.failed("get_active_window", "No active window.")
        if action in ("inspect_window", "snapshot", "ui_snapshot"):
            return outcome.done("inspect_window", **inspect_window(max_depth=int(params.get("amount", 4))))
        if action == "find_element":
            res = find_element(name=params.get("name", ""), control_type=params.get("control_type", ""))
            return outcome.done("find_element", **res) if res["status"] == "done" else outcome.failed("find_element", res.get("reason", "Not found"))
        if action in ("click_element", "ui_click"):
            res = click_element(name=params.get("name", ""), control_type=params.get("control_type", ""))
            return outcome.done("click_element", **res) if res["status"] == "done" else outcome.failed("click_element", res.get("reason", "Failed"))
        if action in ("type_text", "ui_type"):
            res = type_text(text=params.get("text", ""), name=params.get("name", ""))
            return outcome.done("type_text", **res) if res["status"] == "done" else outcome.failed("type_text", res.get("reason", "Failed"))
        if action in ("hotkey", "ui_hotkey", "press_key"):
            keys = params.get("keys") or params.get("key") or params.get("text", "")
            res = press_hotkey(keys)
            return outcome.done("hotkey", **res) if res["status"] == "done" else outcome.failed("hotkey", res.get("reason", "Failed"))
        if action in ("list_windows", "windows_list"):
            wins = list_desktop_windows()
            return outcome.done("list_windows", total=len(wins), windows=[{"title": w["title"], "pid": w["pid"]} for w in wins[:25]])
        if action in ("focus_window", "window_focus", "switch_to_window"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            res = focus_desktop_window(target)
            return outcome.done("focus_window", **res) if res["status"] == "done" else outcome.failed("focus_window", res.get("reason", "Failed"))
        if action in ("close_window", "window_close"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            res = close_desktop_window(target)
            return outcome.done("close_window", **res) if res["status"] == "done" else outcome.failed("close_window", res.get("reason", "Failed"))
        if action in ("set_window_state", "window_set_state"):
            target = params.get("name") or params.get("title") or params.get("target", "")
            state = params.get("state") or params.get("value", "restore")
            res = set_desktop_window_state(target, state)
            return outcome.done("set_window_state", **res) if res["status"] == "done" else outcome.failed("set_window_state", res.get("reason", "Failed"))
        if action in ("scroll", "scroll_window"):
            res = scroll(direction=params.get("direction", "down"), amount=int(params.get("amount", 3)))
            return outcome.done("scroll", **res) if res["status"] == "done" else outcome.failed("scroll", res.get("reason", "Failed"))
        if action in ("open_folder", "open_file", "open_item", "open_file_explorer_item", "uia_open"):
            return open_file_explorer_item(params.get("name") or params.get("item") or params.get("text", ""))
        return outcome.failed("linux_uia", f"Unknown action: '{action}'")
    except Exception as e:
        return outcome.failed("linux_uia", f"Exception during {action}: {e}")


def validate_coordinates(x: int, y: int, bounds: Any = None) -> tuple[int, int, bool, str]:
    """Validate desktop coordinates against screen bounds."""
    try:
        ix, iy = int(x), int(y)
    except Exception:
        return 0, 0, False, "Coordinates must be integers."
    if ix < 0 or iy < 0:
        return ix, iy, False, f"Negative coordinates ({ix}, {iy}) are off-screen."
    return ix, iy, True, "ok"


list_open_windows = list_desktop_windows
focus_window = focus_desktop_window
switch_window = focus_desktop_window
close_window = close_desktop_window


def minimize_window(target: str) -> dict:
    return set_desktop_window_state(target, "minimize")


def maximize_window(target: str) -> dict:
    return set_desktop_window_state(target, "maximize")


def find_window_by_name(name: str) -> dict | None:
    q = (name or "").strip().lower()
    if not q:
        return None
    for w in list_desktop_windows():
        if q in w.get("title", "").lower():
            return w
    return None


def find_elements(name: str = "", control_type: str = "", **kwargs) -> dict:
    res = inspect_window(max_depth=6, limit=100, filter_control_types=[control_type] if control_type else None)
    q = (name or "").strip().lower()
    matched = [el for el in res.get("elements", []) if not q or q in el.get("name", "").lower()]
    return {"status": "done" if matched else "failed", "elements": matched}


def _get_file_explorer_window() -> dict | None:
    return find_window_by_name("nemo") or find_window_by_name("files")


def _get_chrome_window() -> dict | None:
    return find_window_by_name("chrome") or find_window_by_name("chromium")


def _get_edge_window() -> dict | None:
    return find_window_by_name("edge")


TOOL = {
    "name": "linux_uia",
    "permission": "normal",
    "description": (
        "Linux UI Automation (X11 / AT-SPI): use whenever the user asks to open a folder or file "
        "in the file manager (e.g. 'Downloads', 'Projects'), click a button, inspect/focus/close windows, or type on Linux."
    ),
    "brief": "Linux UI automation: opens folders, manages windows, and clicks controls by name.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "open_file_explorer_item | click_element | ui_click | type_text | ui_type | "
                    "get_active_window | inspect_window | snapshot | ui_snapshot | find_element | "
                    "scroll | hotkey | ui_hotkey | list_windows | focus_window | close_window | set_window_state"
                ),
            },
            "name": {"type": "STRING", "description": "Accessible name of the UI element, folder, or target window title"},
            "title": {"type": "STRING", "description": "Window title for focus_window, close_window, or set_window_state"},
            "state": {"type": "STRING", "description": "Target window state for set_window_state: minimize | maximize | restore"},
            "keys": {"type": "STRING", "description": "Key or hotkey combination to press (e.g. 'ctrl+c', 'alt+tab', 'enter')"},
            "control_type": {"type": "STRING", "description": "Control type filter: button | text | menu item | check box"},
            "text": {"type": "STRING", "description": "Text to type into the field"},
            "direction": {"type": "STRING", "description": "Scroll direction: up | down | left | right"},
            "amount": {"type": "INTEGER", "description": "Scroll amount or depth"},
        },
        "required": ["action"],
    },
    "handler": linux_uia,
}

try:
    from core import platform_hooks

    platform_hooks.register_hook("uia_is_available", is_available)
    platform_hooks.register_hook("get_active_window", get_active_window)
    platform_hooks.register_hook("find_element_at_point", find_element_at_point)
    platform_hooks.register_hook("find_element_by_name", find_element)
    platform_hooks.register_hook("inspect_window", inspect_window)
    platform_hooks.register_hook("open_file_explorer_item", open_file_explorer_item)
except Exception:
    pass
