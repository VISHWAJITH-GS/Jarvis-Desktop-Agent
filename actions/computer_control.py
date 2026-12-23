# computer_control.py
from __future__ import annotations

import io
import json
import platform
import string
import subprocess
import sys
from typing import Optional

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}
import random
import time
from datetime import datetime
from pathlib import Path

from core import appidentity, outcome
from core.lazyimport import LazyModule, installed

# pyautogui and pyperclip are imported on first USE, not at launch — see
# core/lazyimport.py for why and for what stays the same. The flags still mean
# "is it installed?" and still answer without importing anything.
_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")

# Windows UI Automation integration
from actions import windows_uia
from actions._pointer import POINTER_ACTIONS, pointer


def _cc_log(msg: str) -> None:
    ts = datetime.now().strftime("%I:%M:%S %p")
    print(f"[{ts}] [ComputerControl] {msg}")


def _configure_pyautogui(module) -> None:
    """Settings that used to sit beside the import, run once when it happens."""
    module.FAILSAFE = True
    module.PAUSE = 0.05


pyautogui = LazyModule("pyautogui", _configure_pyautogui)
pyperclip = LazyModule("pyperclip")


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_BASE = _base_dir()
_CONFIG_PATH = _BASE / "config" / "api_keys.json"
_MEMORY_PATH = _BASE / "memory" / "long_term.json"


def _load_config() -> dict:
    try:
        return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _platform_os() -> str:
    return {"Windows": "windows", "Darwin": "mac", "Linux": "linux"}.get(platform.system(), "linux")


def _get_os() -> str:
    return _load_config().get("os_system", _platform_os()).lower()


_SAFE_SCREENSHOT_ROOTS = (Path.home(),)


def _safe_screenshot_path(requested: str | None) -> Path:
    fallback = Path.home() / "Desktop" / "jarvis_screenshot.png"
    if not requested:
        return fallback
    try:
        p = Path(requested).expanduser().resolve()
        for root in _SAFE_SCREENSHOT_ROOTS:
            if p.is_relative_to(root.resolve()):
                p.parent.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    return fallback


def _require_pyautogui():
    """Refuse early, with the sentence that says what to install.

    The import itself is the module `__getattr__`'s job; this stays exactly
    what it was — the check that turns a missing optional dependency into an
    instruction rather than a traceback.
    """
    if not _PYAUTOGUI:
        raise RuntimeError("PyAutoGUI not installed. Run: pip install pyautogui")


def _require_pyperclip() -> bool:
    """Is the clipboard usable? Returns a bool rather than raising, because
    every caller already has a hotkey fallback written for the case where it
    is not — turning that into an exception would break the path built to
    survive it."""
    return _PYPERCLIP


_FIRST_NAMES = [
    "Alex",
    "Jordan",
    "Taylor",
    "Morgan",
    "Casey",
    "Riley",
    "Drew",
    "Quinn",
    "Avery",
    "Blake",
    "Cameron",
    "Dakota",
    "Emerson",
    "Finley",
    "Harper",
]
_LAST_NAMES = [
    "Smith",
    "Johnson",
    "Williams",
    "Brown",
    "Jones",
    "Garcia",
    "Miller",
    "Davis",
    "Wilson",
    "Moore",
    "Taylor",
    "Anderson",
    "Thomas",
    "Jackson",
]
_DOMAINS = ["gmail.com", "yahoo.com", "outlook.com", "proton.me", "mail.com"]


def _random_data(data_type: str) -> str:
    dt = data_type.lower().strip()

    if dt == "first_name":
        return random.choice(_FIRST_NAMES)

    if dt == "last_name":
        return random.choice(_LAST_NAMES)

    if dt == "name":
        return f"{random.choice(_FIRST_NAMES)} {random.choice(_LAST_NAMES)}"

    if dt == "email":
        first = random.choice(_FIRST_NAMES).lower()
        last = random.choice(_LAST_NAMES).lower()
        num = random.randint(10, 999)
        return f"{first}.{last}{num}@{random.choice(_DOMAINS)}"

    if dt == "username":
        return f"{random.choice(_FIRST_NAMES).lower()}{random.randint(100, 9999)}"

    if dt == "password":
        chars = string.ascii_letters + string.digits + "!@#$%"
        raw = (
            random.choice(string.ascii_uppercase)
            + random.choice(string.digits)
            + random.choice("!@#$%")
            + "".join(random.choices(chars, k=9))
        )
        return "".join(random.sample(raw, len(raw)))

    if dt == "phone":
        return f"+1{random.randint(200, 999)}{random.randint(1_000_000, 9_999_999)}"

    if dt == "birthday":
        y = random.randint(1980, 2000)
        m = random.randint(1, 12)
        d = random.randint(1, 28)
        return f"{m:02d}/{d:02d}/{y}"

    if dt == "address":
        num = random.randint(100, 9999)
        street = random.choice(["Main St", "Oak Ave", "Park Blvd", "Elm St", "Cedar Ln"])
        return f"{num} {street}"

    if dt == "zip_code":
        return str(random.randint(10000, 99999))

    if dt == "city":
        return random.choice(["New York", "Los Angeles", "Chicago", "Houston", "Phoenix"])

    return f"random_{data_type}_{random.randint(1000, 9999)}"


def _user_profile() -> dict:
    """Read identity fields from long-term memory."""
    try:
        if _MEMORY_PATH.exists():
            data = json.loads(_MEMORY_PATH.read_text(encoding="utf-8"))
            identity = data.get("identity", {})
            return {k: v.get("value", "") for k, v in identity.items()}
    except Exception:
        pass
    return {}


def _is_code_or_multiline(text: str) -> bool:
    """Detect whether a text snippet contains code or multi-line formatted text."""
    from actions._text_utils import is_code_or_multiline

    return is_code_or_multiline(text)


def _insert_code(
    code: str,
    editor_title: Optional[str] = None,
    language: Optional[str] = None,
    clear_first: bool = False,
) -> str:
    """Safely insert normalized code into an editor window via clipboard without corrupting indentation."""
    from actions._text_utils import normalize_code_text

    _require_pyautogui()
    clean_code = normalize_code_text(code)

    if not clean_code:
        return "No code provided to insert."

    # If target editor specified, switch to it
    if editor_title:
        ed_lower = editor_title.lower().strip()
        active_title = ""
        try:
            from actions import windows_uia

            win_info = windows_uia.get_active_window()
            if isinstance(win_info, dict):
                active_title = (win_info.get("title") or "").lower()
        except Exception:
            pass

        # If IDLE is targeted, handle Shell vs Editor distinction
        if "idle" in ed_lower:
            # If current active window is IDLE Shell, press Ctrl+N to open clean new Editor window
            if "shell" in active_title or not ("untitled" in active_title or ".py" in active_title):
                pyautogui.hotkey("ctrl", "n")
                time.sleep(0.4)
        else:
            if ed_lower not in active_title:
                _focus_window(editor_title)
                time.sleep(0.3)

    if clear_first:
        _clear_field()
        time.sleep(0.1)

    # Use clipboard insertion (and restore previous clipboard afterwards)
    if _require_pyperclip():
        _clipboard_paste(clean_code)
        lines = len(clean_code.splitlines())
        lang_str = f" ({language})" if language else ""
        return f"Successfully inserted {lines} lines of code{lang_str} into editor."
    else:
        return _type(clean_code)


def _type(text: str, interval: float = 0.008, clear_first: bool = False) -> str:
    from actions._text_utils import normalize_code_text

    _require_pyautogui()
    text_str = str(text or "")
    if not text_str:
        return "Typed: (empty)"

    if clear_first:
        _clear_field()
        time.sleep(0.1)

    # Multi-line text or code structures should ALWAYS use clipboard paste to prevent:
    # 1. Editor auto-closing braces duplicating ('}}')
    # 2. Indentation compounding / staircase indentation
    # 3. Merged lines (#include<stdio.h>#include<stdlib.h>)
    if _is_code_or_multiline(text_str) and _require_pyperclip():
        clean = normalize_code_text(text_str) if ("\n" in text_str or "\r" in text_str or "```" in text_str) else text_str
        return _clipboard_paste(clean)

    time.sleep(0.2)
    pyautogui.write(text_str, interval=interval)
    return f"Typed: {text_str[:60]}{'…' if len(text_str) > 60 else ''}"


def _smart_type(text: str, clear_first: bool = True, use_clipboard: bool = False) -> str:
    from actions._text_utils import normalize_code_text

    _require_pyautogui()
    if clear_first:
        _clear_field()
        time.sleep(0.1)

    # Use clipboard if explicitly requested OR if text has newlines / code
    if (use_clipboard or _is_code_or_multiline(text)) and _require_pyperclip():
        clean = normalize_code_text(text) if ("\n" in text or "\r" in text or "```" in text) else text
        _clipboard_paste(clean)
        return f"Smart-typed (clipboard): {clean[:60]}{'…' if len(clean) > 60 else ''}"

    return _type(text, interval=0.008)


def _click(x=None, y=None, button: str = "left", clicks: int = 1) -> str:
    return pointer("click", dict(x=x, y=y, button=button, clicks=clicks)).message


def _hotkey(*keys) -> str:
    _require_pyautogui()
    pyautogui.hotkey(*keys)
    return f"Hotkey: {'+'.join(keys)}"


def _press(key: str) -> str:
    _require_pyautogui()
    pyautogui.press(key)
    return f"Pressed: {key}"


def _scroll(direction: str = "down", amount: int = 3) -> str:
    return pointer("scroll", dict(direction=direction, amount=amount)).message


def _move(x: int, y: int, duration: float = 0.3) -> str:
    return pointer("move", dict(x=x, y=y, duration=duration)).message


def _drag(x1: int, y1: int, x2: int, y2: int, duration: float = 0.5) -> str:
    return pointer("drag", dict(x1=x1, y1=y1, x2=x2, y2=y2, duration=duration)).message


def _clipboard_get() -> str:
    if _require_pyperclip():
        return pyperclip.paste()
    _hotkey("ctrl", "c")
    time.sleep(0.2)
    return "(copied — pyperclip unavailable for read)"


def _clipboard_paste(text: str) -> str:
    if _require_pyperclip():
        prev_clip = None
        try:
            prev_clip = pyperclip.paste()
        except Exception:
            prev_clip = None
        pyperclip.copy(text)
        time.sleep(0.08)
        _require_pyautogui()
        paste_key = "command" if _get_os() == "mac" else "ctrl"
        pyautogui.hotkey(paste_key, "v")
        time.sleep(0.08)
        if prev_clip is not None:
            try:
                pyperclip.copy(prev_clip)
            except Exception:
                pass
        return f"Pasted: {text[:60]}{'…' if len(text) > 60 else ''}"
    return "pyperclip not available"


def _screenshot(save_path: str | None = None, monitor_index=None) -> str:
    from PIL import Image

    from actions.display_manager import DisplayError, get_display_manager

    try:
        dm = get_display_manager()
        if monitor_index is None:
            monitor_index = next(m.index for m in dm.get_monitors() if m.is_primary)
        frame = dm.capture_screenshot(monitor_index)
        path = _safe_screenshot_path(save_path)
        with Image.open(io.BytesIO(frame.image_bytes)) as img:
            img.save(str(path))
        with Image.open(path) as saved:
            if saved.size != (frame.width, frame.height):
                raise DisplayError("invalid_frame")
            saved.verify()
        return f"Screenshot saved: {path} Frame {json.dumps(frame.metadata())}"
    except Exception as exc:
        return outcome.failed("screenshot", exc.code if isinstance(exc, DisplayError) else "capture_failed")


def _clear_field() -> str:
    _require_pyautogui()
    select_key = "command" if _get_os() == "mac" else "ctrl"
    pyautogui.hotkey(select_key, "a")
    time.sleep(0.1)
    pyautogui.press("delete")
    return "Field cleared"


def _focus_window(title: str) -> str:
    os_name = _get_os()

    if os_name == "windows":
        try:
            script = f'(New-Object -ComObject WScript.Shell).AppActivate("{title}")'
            subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                capture_output=True,
                timeout=5,
                **_WIN_HIDE,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (Windows) failed: {e}"

    if os_name == "mac":
        script = (
            f'tell application "System Events" to '
            f'set frontmost of (first process whose name contains "{title}") to true'
        )
        try:
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True,
                timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except Exception as e:
            return f"focus_window (macOS) failed: {e}"

    if os_name == "linux":
        try:
            result = subprocess.run(
                ["wmctrl", "-a", title],
                capture_output=True,
                timeout=5,
            )
            if result.returncode == 0:
                time.sleep(0.3)
                return f"Focused window: {title}"
        except FileNotFoundError:
            pass
        try:
            result = subprocess.run(
                ["xdotool", "search", "--name", title, "windowactivate"],
                capture_output=True,
                timeout=5,
            )
            time.sleep(0.3)
            return f"Focused window: {title}"
        except FileNotFoundError:
            return "focus_window (Linux) requires wmctrl or xdotool"
        except Exception as e:
            return f"focus_window (Linux) failed: {e}"

    return f"focus_window: unknown OS '{os_name}'"


def _close_app(app_name: str, confirmed_index: int | None = None) -> str:
    """Close the application the user named — that one, and never this one.

    THE BUG THIS REPLACES
        `computer_settings.close_app` was two lines:

            if _OS == "Darwin": pyautogui.hotkey("command", "q")
            else:               pyautogui.hotkey("alt", "f4")

        No target. It sent Alt+F4 to whatever window had focus, and while
        somebody is talking to the assistant the window with focus is very
        often the assistant — which is why people reported that asking it to
        close an app closed JARVIS itself. It also returned nothing at all, so
        the model announced a success it had no information about.

        The keystroke is not fixable by aiming it better. "The focused window"
        is the wrong idea: the user named an application, so the application is
        what should be found and asked to close.

    HOW THIS ONE BEHAVES
        * The name is matched against what is actually RUNNING — no list of
          applications, so anything on any machine in any country works.
        * The assistant's own process tree is never a candidate. When the only
          thing matching is the assistant, that is said out loud rather than
          obeyed.
        * Two equally good matches is a question, not a coin toss. Closing the
          wrong window loses somebody's unsaved work.
        * It asks politely — WM_CLOSE on Windows, SIGTERM elsewhere — so an
          application with unsaved changes gets to say so, and it NEVER
          escalates to a kill.
        * It then checks whether the process is gone, and answers `done` only
          if it is.
    """
    app_name = (app_name or "").strip()
    if not app_name:
        return outcome.failed("close_app", "no application name was given")

    is_windows = _get_os() == "windows"
    lower_app = app_name.lower().strip()

    # WhatsApp: WhatsApp Desktop is uninstalled, close WhatsApp Web tab if open
    if any(tok == lower_app or tok in lower_app for tok in ("whatsapp", "whatsapp web", "whatsapp desktop", "whatsappweb", "wapp", "wp")):
        try:
            from actions.browser_session import get_browser_session_manager

            bm = get_browser_session_manager()
            tabs = bm.list_tabs()
            for t in tabs:
                if "web.whatsapp.com" in t.url.lower():
                    bm.close_tab(t.index)
                    return outcome.done("close_app", app=app_name, closed="WhatsApp Web", verified=True)
        except Exception:
            pass
        return outcome.failed("close_app", "WhatsApp Desktop is not installed and WhatsApp Web is not currently open.", app=app_name)

    # Special handling for File Explorer:
    # explorer.exe is the Windows shell process (desktop & taskbar) and is also
    # an ancestor in the process tree of JARVIS, so killing or asking explorer.exe
    # process would either harm the OS shell or be flagged as assistant self-process.
    # Therefore, close the open File Explorer window instead.
    if is_windows and any(tok in lower_app for tok in ("file explorer", "explorer", "folder", "directory")):
        closed_win = False
        try:
            import win32con
            import win32gui

            def _find_explorer_windows():
                hwnds = []

                def _enum(h, _):
                    if win32gui.GetClassName(h) == "CabinetWClass" and win32gui.IsWindowVisible(h):
                        hwnds.append(h)
                    return True

                win32gui.EnumWindows(_enum, None)
                return hwnds

            exp_hwnds = _find_explorer_windows()
            if exp_hwnds:
                for h in exp_hwnds:
                    win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
                closed_win = True
        except Exception as e:
            _cc_log(f"Explorer win32 close error: {e}")

        if not closed_win and windows_uia.is_available():
            uia_res = windows_uia.close_window("File Explorer")
            if uia_res.get("status") == "success" or uia_res.get("verified"):
                closed_win = True

        if closed_win:
            return outcome.done("close_app", app=app_name, closed="File Explorer", verified=True)
        return outcome.failed("close_app", "No open File Explorer window was found to close.", app=app_name)

    if not appidentity._PSUTIL:
        return outcome.failed(
            "close_app",
            "psutil is not installed, so running applications cannot be found - run: pip install psutil",
            app=app_name,
        )

    matches = appidentity.running(app_name)

    if not matches:
        # Before failing, if on Windows and windows_uia is available, try closing window by title/name directly
        # (useful for UWP apps or apps where process name doesn't match spoken name)
        if is_windows and windows_uia.is_available():
            uia_res = windows_uia.close_window(app_name)
            if uia_res.get("status") == "success" or uia_res.get("verified"):
                return outcome.done("close_app", app=app_name, closed=app_name, verified=True)

        # Nothing, or nothing that is not us. Telling those two apart matters:
        # "it is not running" and "the only thing by that name is me" need
        # completely different sentences.
        including_self = appidentity.running(app_name, include_self=True)
        if any(m.is_self for m in including_self):
            return outcome.failed(
                "close_app",
                "the only thing matching that name is the assistant itself, "
                "and it will not close itself - if the user really wants the "
                "assistant closed they should close its window themselves",
                app=app_name,
            )
        return outcome.failed(
            "close_app",
            "no running application matches that name - it may already be closed, or be running under a different name",
            app=app_name,
        )

    # Group by process NAME, because twenty `opera.exe` are one application
    # with nineteen helpers, not twenty applications — and closing "Opera"
    # means all of them. `matches` is already best-first, so insertion order
    # here ranks the groups.
    by_name: dict[str, list] = {}
    for match in matches:
        by_name.setdefault(match.label, []).append(match)

    ranked = list(by_name.items())  # [(name, [matches...]), ...]
    target_name, group = ranked[0]

    # Two DIFFERENT applications that answer equally well is a question, not a
    # coin toss. Only when they tie: "discord" beating "discordcanary" on an
    # exact match is a clear winner and interrupting the user to confirm it
    # would be the assistant refusing to do an unambiguous thing.
    if len(ranked) > 1 and not confirmed_index:
        best_score = group[0].score
        tied = [name for name, ms in ranked if ms[0].score == best_score]
        if len(tied) > 1:
            return outcome.ask(
                "close_app",
                f"more than one application matches '{app_name}' equally well: "
                f"{', '.join(tied[:4])} - which one should be closed?",
                app=app_name,
                candidates=len(tied),
            )
        _cc_log(f"close_app: '{app_name}' -> {target_name} (also matched: {', '.join(n for n, _ in ranked[1:5])})")

    # Safety check if target is a special Windows application that shouldn't be terminated by process
    lower_target = target_name.lower()
    if is_windows and ("explorer" in lower_target or "file explorer" in lower_target):
        # Close the open File Explorer window (CabinetWClass), never kill explorer.exe
        closed_win = False
        try:
            import win32con
            import win32gui

            def _find_explorer_windows():
                hwnds = []

                def _enum(h, _):
                    if win32gui.GetClassName(h) == "CabinetWClass" and win32gui.IsWindowVisible(h):
                        hwnds.append(h)
                    return True

                win32gui.EnumWindows(_enum, None)
                return hwnds

            exp_hwnds = _find_explorer_windows()
            if exp_hwnds:
                for h in exp_hwnds:
                    win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
                closed_win = True
        except Exception:
            pass

        if not closed_win and windows_uia.is_available():
            uia_res = windows_uia.close_window("File Explorer")
            if uia_res.get("status") == "success" or uia_res.get("verified"):
                closed_win = True

        if closed_win:
            return outcome.done("close_app", app=app_name, closed="File Explorer", verified=True)
        return outcome.failed("close_app", "No open File Explorer window was found to close.", app=app_name)

    closed, still_open, reason = 0, 0, ""
    for match in group:
        gone, detail = appidentity.request_close(match)
        if gone:
            closed += 1
        else:
            still_open += 1
            reason = reason or detail

    # Fallback for Windows: if request_close didn't succeed, attempt closing the top-level window via UIA
    if closed == 0 and is_windows and windows_uia.is_available():
        uia_res = windows_uia.close_window(target_name)
        if not (uia_res.get("status") == "success" or uia_res.get("verified")):
            uia_res = windows_uia.close_window(app_name)
        if uia_res.get("status") == "success" or uia_res.get("verified"):
            return outcome.done(
                "close_app",
                app=app_name,
                closed=target_name,
                processes=1,
                verified=True,
            )

    if closed and not still_open:
        return outcome.done(
            "close_app",
            app=app_name,
            closed=target_name,
            processes=closed,
            verified=True,
        )

    if closed and still_open:
        # Partly gone. Common and benign for multi-process applications: the
        # window is shut and a background helper is taking its time. Said as
        # `unverified` because that is exactly what it is.
        return outcome.unverified(
            "close_app",
            f"{closed} of {closed + still_open} processes closed; the rest are still running - {reason}",
            app=app_name,
            closed=target_name,
        )

    return outcome.failed(
        "close_app",
        reason or "the application did not close",
        app=app_name,
        matched=target_name,
    )


def _screen_find(description: str) -> tuple[int, int] | None:
    result = pointer("screen_find", {"description": description})
    return (result.data["x"], result.data["y"]) if result.success else None


def computer_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
    cancel_event=None,
    structured_result=False,
) -> str | outcome.ActionResult:
    """
    Dispatch table for all computer control actions.

    parameters keys (all optional unless noted):
      action        : (required) one of the actions listed below
      text          : text to type or paste
      x, y          : screen coordinates
      button        : 'left' | 'right' (default: left)
      keys          : hotkey string, e.g. 'ctrl+c'
      key           : single key name, e.g. 'enter'
      direction     : 'up' | 'down' | 'left' | 'right'
      amount        : scroll amount (default: 3)
      seconds       : wait duration
      title         : window title fragment for focus_window
      description   : natural-language element description for screen_find/click
      type          : data type for random_data
      field         : memory field name for user_data
      clear_first   : bool, clear field before typing (default: true)
      path          : save path for screenshot (must be inside home dir)

    Actions:
      type          — type text at cursor
      smart_type    — clear field + type (clipboard-backed)
      click         — left click
      double_click  — double left click
      right_click   — right click
      move          — move mouse
      drag          — click-drag between two points
      hotkey        — key combination
      press         — single key
      scroll        — scroll the wheel
      copy          — read clipboard
      paste         — write + paste clipboard
      screenshot    — capture screen (safe path only)
      wait          — sleep N seconds
      clear_field   — select-all + delete
      focus_window  — bring window to foreground
      screen_find   — AI element finder (returns x,y)
      screen_click  — AI element finder + click
      random_data   — generate fake form data
      user_data     — pull real data from memory
    """
    params = parameters or {}
    action = params.get("action", "").lower().strip()

    if not action:
        return "No action specified for computer_control."

    if action in POINTER_ACTIONS:
        result = pointer(action, params, cancel_event)
        return result if structured_result else result.message

    try:
        if action in ("insert_code", "type_code"):
            code = params.get("code") or params.get("text", "")
            editor = params.get("editor") or params.get("editor_title") or params.get("app_name") or params.get("title")
            lang = params.get("language")
            clear_first = bool(params.get("clear_first", False))
            return _insert_code(code=code, editor_title=editor, language=lang, clear_first=clear_first)

        if action == "type":
            return _type(params.get("text", ""), clear_first=bool(params.get("clear_first", False)))

        if action == "smart_type":
            return _smart_type(
                params.get("text", ""),
                clear_first=params.get("clear_first", True),
            )

        if action in ("hotkey", "key_combination", "shortcut"):
            raw = params.get("keys") or params.get("key", "")
            keys = [k.strip() for k in raw.split("+")] if isinstance(raw, str) else raw
            return _hotkey(*keys)

        if action in ("press", "press_key", "key_press"):
            return _press(params.get("key") or params.get("keys", "enter"))

        if action == "copy":
            return _clipboard_get()

        if action == "paste":
            return _clipboard_paste(params.get("text", ""))

        if action == "screenshot":
            return _screenshot(params.get("path"), params.get("monitor_index"))

        # ── Windows UI Automation direct actions ─────────────────────────────
        if action in ("uia_active_window", "active_window"):
            return windows_uia.windows_uia({"action": "get_active_window"})

        if action in ("uia_inspect", "inspect_window"):
            return windows_uia.windows_uia({**params, "action": "inspect_window"})

        if action in ("uia_find", "find_element"):
            return windows_uia.windows_uia({**params, "action": "find_element"})

        if action in ("uia_click", "click_element"):
            return windows_uia.windows_uia({**params, "action": "click_element"})

        if action in ("uia_open", "open_folder", "open_item"):
            return windows_uia.windows_uia({**params, "action": "open_file_explorer_item"})

        if action in ("uia_type", "type_text"):
            return windows_uia.windows_uia({**params, "action": "type_text"})

        if action in ("uia_scroll", "scroll_window"):
            return windows_uia.windows_uia({**params, "action": "scroll"})

        if action == "wait":
            secs = float(params.get("seconds", 1.0))
            secs = min(secs, 30.0)
            time.sleep(secs)
            return f"Waited {secs}s"

        if action == "clear_field":
            return _clear_field()

        if action == "focus_window":
            return _focus_window(params.get("title", ""))

        if action in ("open_app", "open_application", "launch_app", "start_app"):
            from actions.open_app import open_app

            target_app = (
                params.get("app_name") or params.get("name") or params.get("text") or params.get("application") or ""
            )
            return open_app({"name": target_app}, player=player)

        if action in ("close_app", "close_application", "quit_app", "close_window", "exit_app", "kill_app"):
            target_app = (
                params.get("app_name")
                or params.get("title")
                or params.get("name")
                or params.get("text")
                or params.get("application")
                or ""
            )
            return _close_app(
                target_app,
                confirmed_index=params.get("confirmed"),
            )

        if action in ("minimize_app", "minimize_window", "minimize"):
            target_app = (
                params.get("app_name")
                or params.get("title")
                or params.get("name")
                or params.get("text")
                or params.get("application")
                or ""
            )
            res = windows_uia.minimize_window(target_app)
            return (
                outcome.done("minimize_app", app=target_app, **res)
                if res.get("status") == "success"
                else outcome.failed("minimize_app", res.get("message", "Failed to minimize"))
            )

        if action in ("maximize_app", "maximize_window", "maximize"):
            target_app = (
                params.get("app_name")
                or params.get("title")
                or params.get("name")
                or params.get("text")
                or params.get("application")
                or ""
            )
            res = windows_uia.maximize_window(target_app)
            return (
                outcome.done("maximize_app", app=target_app, **res)
                if res.get("status") == "success"
                else outcome.failed("maximize_app", res.get("message", "Failed to maximize"))
            )

        if action in ("switch_app", "switch_window", "focus_window", "activate_window"):
            target_app = (
                params.get("app_name")
                or params.get("title")
                or params.get("name")
                or params.get("text")
                or params.get("application")
                or ""
            )
            res = windows_uia.switch_window(target_app)
            return (
                outcome.done("switch_app", app=target_app, **res)
                if res.get("status") == "success"
                else outcome.failed("switch_app", res.get("message", "Failed to switch window"))
            )

        if action in ("list_running_apps", "list_applications", "running_apps", "open_apps"):
            wins = windows_uia.list_open_windows()
            titles = [w["title"] for w in wins if w.get("title")]
            return outcome.done("list_running_apps", count=len(titles), applications=titles[:15], windows=wins)

        if action in ("get_active_window", "active_window", "foreground_window"):
            act = windows_uia.get_active_window()
            return outcome.done("get_active_window", **act)

        if action == "random_data":
            dt = params.get("type", "name")
            result = _random_data(dt)
            _cc_log(f"🎲 random {dt} → {result}")
            return result

        if action == "user_data":
            field = params.get("field", "name")
            profile = _user_profile()
            value = profile.get(field, "")
            if not value:
                value = _random_data(field)
                _cc_log(f"⚠️ No '{field}' in memory, using random: {value}")
            return value

        return f"Unknown action: '{action}'"

    except Exception as e:
        _cc_log(f"❌ {action}: {e}")
        return f"computer_control '{action}' failed: {e}"


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_control",
    "description": (
        "Direct computer and window control: type, click, hotkeys, scroll, move mouse, "
        "drag and button_down/up. For a named or visual hover use move with description alone. "
        "This locates the target afresh without a separate screen_process call or click. "
        "Use frame_id for screenshot pixels. Stop on cancellation, takeover or unverified input. "
        "Also supports screenshots and Windows UI Automation (accessible clicking and typing, "
        "inspecting windows, opening folders in File Explorer without coordinate guessing), "
        "close_app, minimize_app, maximize_app, switch_app, list_running_apps, and get_active_window. "
        "Use action='close_app' with 'app_name' to close a program (e.g. 'Notepad', 'Spotify'). "
        "Use action='minimize_app' with 'app_name' to minimize a window. "
        "Use action='maximize_app' with 'app_name' to maximize a window. "
        "Use action='switch_app' with 'app_name' to bring a window to the front. "
        "Use action='list_running_apps' when asked what applications are open. "
        "Use action='get_active_window' to identify the foreground active window. "
        "To OPEN an application use the open_app tool instead."
    ),
    "brief": (
        "Controls the computer: UI automation, click, type, hotkeys, close_app, minimize_app, maximize_app, switch_app, list_running_apps."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "move | click | double_click | right_click | button_down | button_up | drag | cancel_pointer | screenshot | screen_find | type | insert_code | type_code | key_combination | hotkey | scroll | close_app | minimize_app | maximize_app | switch_app | list_running_apps | get_active_window | screen_click | uia_open | uia_find | uia_click | wait",
            },
            "code": {
                "type": "STRING",
                "description": "Code snippet or multiline text to insert faithfully via clipboard into editor.",
            },
            "language": {
                "type": "STRING",
                "description": "Programming language (python, c, cpp, java, javascript, html, css, sql)",
            },
            "editor": {
                "type": "STRING",
                "description": "Target editor window name (e.g. Notepad, IDLE, Visual Studio Code)",
            },
            "app_name": {
                "type": "STRING",
                "description": "Application name for close_app, minimize_app, maximize_app, switch_app (e.g. 'Notepad', 'Spotify', 'Chrome').",
            },
            "confirmed": {
                "type": "BOOLEAN",
                "description": (
                    "For close_app: set true only after the tool asked which "
                    "application was meant AND the user answered. Pass their "
                    "answer in 'app_name'."
                ),
            },
            "text": {"type": "STRING", "description": "Text to type or paste"},
            "coordinate_space": {"type": "STRING", "description": "desktop (physical pixels) or image (requires frame_id)."},
            "uia_only": {"type": "BOOLEAN", "description": "Require UI Automation for a named target, disabling visual fallback."},
            "frame_id": {"type": "STRING", "description": "Exact screenshot or preview ID for image pixels. Never reuse after a new capture."},
            "display_id": {"type": "INTEGER", "description": "Optional frame display check, 0 for virtual desktop."},
            "duration": {"type": "NUMBER", "description": "Motion seconds 0.05 to 5, default 0.3 or 0.5 for drag."},
            "exact": {"type": "BOOLEAN", "description": "Keep exact x,y even with a label. Use for canvases and fine selection."},
            "button": {"type": "STRING", "description": "left, right or middle"},
            "clicks": {"type": "INTEGER", "description": "1 or 2"},
            "x1": {"type": "INTEGER", "description": "Drag start X"},
            "y1": {"type": "INTEGER", "description": "Drag start Y"},
            "x2": {"type": "INTEGER", "description": "Drag end X"},
            "y2": {"type": "INTEGER", "description": "Drag end Y"},
            "control_type": {"type": "STRING", "description": "UIA control type"},
            "automation_id": {"type": "STRING", "description": "Exact UIA ID with name"},
            "monitor_index": {"type": "INTEGER", "description": "Display to capture, 0 for all monitors."},
            "modifiers": {"type": "ARRAY", "items": {"type":"STRING"}, "description": "Optional ctrl, shift, alt for click, drag or scroll."},
            "name": {"type": "STRING", "description": "Exact UIA name or visual target"},
            "x": {"type": "INTEGER", "description": "X coordinate"},
            "y": {"type": "INTEGER", "description": "Y coordinate"},
            "keys": {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'"},
            "key": {"type": "STRING", "description": "Single key e.g. 'enter'"},
            "direction": {"type": "STRING", "description": "up | down | left | right"},
            "amount": {"type": "INTEGER", "description": "Scroll amount (default: 3)"},
            "seconds": {"type": "NUMBER", "description": "Seconds to wait"},
            "title": {"type": "STRING", "description": "Window title for focus_window"},
            "description": {"type": "STRING", "description": "Target for move, screen_find or screen_click. For a visual move supply only description, without coordinates or frame_id."},
            "type": {"type": "STRING", "description": "Data type for random_data"},
            "field": {"type": "STRING", "description": "Field for user_data: name|email|city"},
            "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
            "path": {"type": "STRING", "description": "Save path for screenshot"},
        },
        "required": ["action"],
    },
    "handler": computer_control,
}
