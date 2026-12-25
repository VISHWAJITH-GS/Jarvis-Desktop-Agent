"""Shared request normalization, validation, serialization, and dispatch for desktop input.

All desktop input routes (computer_control, windows_uia, computer_use_engine)
normalize requests here before touching a pointer or keyboard backend.
"""

from __future__ import annotations

import ctypes
import logging
import platform
import re
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from actions import windows_uia
from actions._pointer import POINTER_ACTIONS, pointer as _default_pointer
from actions._text_utils import is_code_or_multiline, normalize_code_text
from actions.display_manager import DisplayError, get_display_manager
from core import outcome

logger = logging.getLogger(__name__)

_KEY_ALIASES = {
    "control": "ctrl",
    "lctrl": "ctrlleft",
    "rctrl": "ctrlright",
    "return": "enter",
    "esc": "escape",
    "windows": "win",
    "super": "win",
    "cmd": "command",
    "del": "delete",
    "ins": "insert",
    "bs": "backspace",
    "spacebar": "space",
    "pgup": "pageup",
    "pgdn": "pagedown",
    "arrow_up": "up",
    "arrow_down": "down",
    "arrow_left": "left",
    "arrow_right": "right",
}

_MODIFIER_KEYS = frozenset({"ctrl", "alt", "shift", "win", "command", "ctrlleft", "ctrlright"})
_SECRET_FIELD_RE = re.compile(r"pass(?:word|code)|pin\b|otp|cvv|cvc|card\s*number|secret", re.I)
_APP_HINT_RE = re.compile(
    r"\b(brave|chrome|edge|notepad|calculator|explorer|file explorer|vs code|vscode|spotify)\b",
    re.I,
)

_GUIDED_MODE_OVERRIDE: Optional[bool] = None
_CURSOR_OBSERVER: Optional[Callable[[Optional[dict]], None]] = None


def is_guided_mode() -> bool:
    """Return True if Guided pointer mode is active."""
    if _GUIDED_MODE_OVERRIDE is not None:
        return _GUIDED_MODE_OVERRIDE
    try:
        from memory.config_manager import get_pointer_mode

        return get_pointer_mode() == "guided"
    except Exception:
        return False


def set_guided_mode(enabled: Optional[bool]) -> None:
    """Set or clear an in-memory Guided mode override (None uses persisted config)."""
    global _GUIDED_MODE_OVERRIDE
    _GUIDED_MODE_OVERRIDE = None if enabled is None else bool(enabled)


def set_cursor_observer(cb: Optional[Callable[[Optional[dict]], None]]) -> None:
    """Register a thread-safe observer receiving Guided cursor state dicts (or None to hide)."""
    global _CURSOR_OBSERVER
    _CURSOR_OBSERVER = cb


def emit_cursor_state(state: Optional[dict]) -> None:
    """Forward cursor state to the registered overlay observer; never fails an action."""
    cb = _CURSOR_OBSERVER
    if cb is None:
        return
    try:
        cb(state)
    except Exception:
        pass

_POINTER_ACTION_ALIASES = {
    **{a: a for a in POINTER_ACTIONS},
    "mouse_down": "button_down",
    "mouse_up": "button_up",
    "ui_click": "click_element",
    "uia_click": "click_element",
    "scroll_window": "scroll",
    "uia_scroll": "scroll",
}

_KEYBOARD_ACTION_ALIASES = {
    "type_text": "type_text",
    "ui_type": "type_text",
    "uia_type": "type_text",
    "type": "type",
    "smart_type": "smart_type",
    "insert_code": "insert_code",
    "type_code": "insert_code",
    "paste": "paste",
    "clear_field": "clear_field",
    "press_key": "press_key",
    "press": "press_key",
    "key_press": "press_key",
    "hotkey": "hotkey",
    "ui_hotkey": "hotkey",
    "key_combination": "hotkey",
    "shortcut": "hotkey",
}

SUPPORTED_ACTIONS = frozenset(_POINTER_ACTION_ALIASES) | frozenset(_KEYBOARD_ACTION_ALIASES)


def normalize_key_name(key: str) -> str:
    cleaned = key.strip().lower()
    return _KEY_ALIASES.get(cleaned, cleaned)


def resolve_target_name(
    params: dict,
    *,
    allow_element_or_name: bool = False,
) -> tuple[Optional[str], Optional[str]]:
    """Map name, element_name, description (and optional element_or_name) into one target."""
    keys = ["name", "element_name", "description"]
    if allow_element_or_name:
        keys.append("element_or_name")
    provided = [(k, params[k]) for k in keys if k in params and params[k] is not None]
    if not provided:
        return None, None
    cleaned: list[str] = []
    for key, val in provided:
        if not isinstance(val, str) or not val.strip():
            return None, f"Target '{key}' cannot be empty."
        cleaned.append(val.strip())
    if len({v.casefold() for v in cleaned}) > 1:
        return None, "Conflicting target names provided (name, element_name, description)."
    return cleaned[0], None


def encode_utf16_clusters(text: str) -> list[list[int]]:
    """Encode text into per-character UTF-16 code-unit clusters (keeping surrogate pairs together)."""
    clusters: list[list[int]] = []
    for ch in text:
        raw = ch.encode("utf-16-le")
        clusters.append([int.from_bytes(raw[i : i + 2], "little") for i in range(0, len(raw), 2)])
    return clusters


# ── Win32 SendInput structures (32-bit and 64-bit safe) ───────────────────────
_INPUT_KEYBOARD = 1
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004
_ULONG_PTR = ctypes.c_size_t


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [
        ("mi", _MOUSEINPUT),
        ("ki", _KEYBDINPUT),
        ("hi", _HARDWAREINPUT),
    ]


class _INPUT(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.DWORD),
        ("union", _INPUT_UNION),
    ]


class WindowsKeyboardBackend:
    """Default keyboard and clipboard backend using Win32 SendInput for Unicode."""

    def _pyautogui(self):
        from actions import computer_control as cc

        return cc.pyautogui

    def _pyperclip(self):
        from actions import computer_control as cc

        return cc.pyperclip

    def _has_pyautogui(self) -> bool:
        from actions import computer_control as cc

        return bool(cc._PYAUTOGUI)

    def _has_pyperclip(self) -> bool:
        from actions import computer_control as cc

        return bool(cc._PYPERCLIP)

    def held_modifiers(self) -> list[str]:
        if sys.platform != "win32":
            return []
        try:
            import win32api

            vks = {"shift": 0x10, "ctrl": 0x11, "alt": 0x12, "win": 0x5B}
            return [name for name, vk in vks.items() if win32api.GetAsyncKeyState(vk) & 0x8000]
        except Exception:
            return []

    def send_unicode(
        self,
        text: str,
        *,
        check_fn: Optional[Callable[[], None]] = None,
        batch_chars: int = 8,
    ) -> tuple[bool, int, int, Optional[str]]:
        if not text:
            return True, 0, 0, None
        clusters = encode_utf16_clusters(text)
        total_expected = sum(len(units) * 2 for units in clusters)

        if sys.platform != "win32":
            if self._has_pyautogui():
                if check_fn:
                    check_fn()
                self._pyautogui().write(text, interval=0.008)
                return True, total_expected, total_expected, None
            return False, 0, total_expected, "windows_input_unavailable"

        user32 = ctypes.windll.user32
        total_sent = 0
        for start in range(0, len(clusters), max(1, batch_chars)):
            if check_fn:
                check_fn()
            chunk = clusters[start : start + max(1, batch_chars)]
            events: list[_INPUT] = []
            for units in chunk:
                for unit in units:
                    down = _INPUT(type=_INPUT_KEYBOARD)
                    down.union.ki = _KEYBDINPUT(wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE, time=0, dwExtraInfo=0)
                    up = _INPUT(type=_INPUT_KEYBOARD)
                    up.union.ki = _KEYBDINPUT(
                        wVk=0, wScan=unit, dwFlags=_KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, time=0, dwExtraInfo=0
                    )
                    events.extend((down, up))
            arr = (_INPUT * len(events))(*events)
            sent = int(user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT)))
            total_sent += sent
            if sent != len(events):
                return False, total_sent, total_expected, "short_write"
            time.sleep(0.01)
        return True, total_sent, total_expected, None

    def send_key(
        self,
        key: str,
        modifiers: Optional[list[str]] = None,
        *,
        check_fn: Optional[Callable[[], None]] = None,
    ) -> None:
        if check_fn:
            check_fn()
        if not self._has_pyautogui():
            raise DisplayError("keyboard_unavailable")
        pg = self._pyautogui()
        mods = [normalize_key_name(m) for m in (modifiers or [])]
        clean_key = normalize_key_name(key)
        if not mods:
            pg.press(clean_key)
            return
        held_by_run: list[str] = []
        try:
            for mod in mods:
                if check_fn:
                    check_fn()
                pg.keyDown(mod)
                held_by_run.append(mod)
            if check_fn:
                check_fn()
            pg.press(clean_key)
        finally:
            for mod in reversed(held_by_run):
                try:
                    pg.keyUp(mod)
                except Exception:
                    logger.error("Failed releasing modifier %s", mod)

    def send_hotkey(self, keys: list[str], *, check_fn: Optional[Callable[[], None]] = None) -> None:
        if check_fn:
            check_fn()
        if not self._has_pyautogui():
            raise DisplayError("keyboard_unavailable")
        clean = [normalize_key_name(k) for k in keys]
        if len(clean) == 1:
            self.send_key(clean[0], check_fn=check_fn)
            return
        self.send_key(clean[-1], modifiers=clean[:-1], check_fn=check_fn)

    def paste_text(self, text: str, *, check_fn: Optional[Callable[[], None]] = None) -> None:
        if check_fn:
            check_fn()
        if not self._has_pyautogui() or not self._has_pyperclip():
            raise DisplayError("clipboard_unavailable")
        clip = self._pyperclip()
        pg = self._pyautogui()
        prev_clip = None
        has_prev = False
        try:
            prev_clip = clip.paste()
            has_prev = prev_clip is not None
        except Exception:
            has_prev = False
        clip.copy(text)
        time.sleep(0.06)
        if check_fn:
            check_fn()
        paste_mod = "command" if platform.system() == "Darwin" else "ctrl"
        pg.hotkey(paste_mod, "v")
        time.sleep(0.08)
        if has_prev:
            try:
                if clip.paste() == text:
                    clip.copy(prev_clip)
            except Exception:
                pass

    def clear_field(self, *, check_fn: Optional[Callable[[], None]] = None) -> None:
        if check_fn:
            check_fn()
        if not self._has_pyautogui():
            raise DisplayError("keyboard_unavailable")
        pg = self._pyautogui()
        select_mod = "command" if platform.system() == "Darwin" else "ctrl"
        pg.hotkey(select_mod, "a")
        time.sleep(0.05)
        if check_fn:
            check_fn()
        pg.press("delete")
        time.sleep(0.05)


_KEYBOARD_BACKEND: Any = None


def get_keyboard_backend():
    global _KEYBOARD_BACKEND
    if _KEYBOARD_BACKEND is None:
        _KEYBOARD_BACKEND = WindowsKeyboardBackend()
    return _KEYBOARD_BACKEND


def set_keyboard_backend(backend: Any) -> Any:
    """Swap the keyboard backend (primarily for deterministic test isolation)."""
    global _KEYBOARD_BACKEND
    prev = _KEYBOARD_BACKEND
    _KEYBOARD_BACKEND = backend
    return prev


@dataclass
class DesktopInputRequest:
    raw_action: str
    canonical_action: str
    kind: str  # "pointer" | "keyboard"
    source: str
    params: dict = field(default_factory=dict)
    target_name: Optional[str] = None
    prefer_uia_pattern: bool = False
    text: Optional[str] = None
    key: Optional[str] = None
    modifiers: list[str] = field(default_factory=list)
    keys: list[str] = field(default_factory=list)
    press_enter: bool = False
    clear_first: bool = False
    control_type: Optional[str] = "Edit"
    editor_title: Optional[str] = None
    language: Optional[str] = None


def normalize_request(
    action: str,
    params: Optional[dict],
    *,
    source: str = "desktop_input",
) -> tuple[Optional[DesktopInputRequest], Optional[outcome.ActionResult]]:
    """Validate and normalize one desktop input request without touching any device."""
    p = dict(params or {})
    raw_action = (action or p.get("action") or "").lower().strip()
    if not raw_action:
        return None, outcome.ActionResult.failed(
            "desktop_input",
            "missing_action",
            message=outcome.failed("desktop_input", "No action specified.", code="missing_action", retry=False),
            data={"code": "missing_action", "retry": False},
        )

    if raw_action in _POINTER_ACTION_ALIASES:
        canonical = _POINTER_ACTION_ALIASES[raw_action]
        norm_params = dict(p)
        # Preserve exact coordinates, frame_id, display_id, etc.; normalize scroll cap and target aliases.
        if canonical == "scroll":
            direction = norm_params.get("direction", "down")
            amount = norm_params.get("amount", 3)
            if direction not in ("up", "down", "left", "right"):
                return None, outcome.ActionResult.failed(
                    canonical,
                    "invalid_scroll",
                    message=outcome.failed(canonical, f"Invalid scroll direction '{direction}'.", code="invalid_scroll", retry=False),
                    data={"code": "invalid_scroll", "retry": False},
                )
            if type(amount) is not int or not 1 <= amount <= 300:
                return None, outcome.ActionResult.failed(
                    canonical,
                    "invalid_scroll",
                    message=outcome.failed(canonical, f"Invalid scroll amount '{amount}'.", code="invalid_scroll", retry=False),
                    data={"code": "invalid_scroll", "retry": False},
                )
            norm_params["direction"] = direction
            norm_params["amount"] = min(amount, 20)
        if canonical in ("click_element", "double_click_element"):
            target_name, err = resolve_target_name(norm_params)
            if err:
                return None, outcome.ActionResult.failed(
                    canonical,
                    "invalid_target",
                    message=outcome.failed(canonical, err, code="invalid_target", retry=False),
                    data={"code": "invalid_target", "retry": False},
                )
            if target_name is not None:
                norm_params["name"] = target_name
        prefer_uia = raw_action in ("ui_click", "uia_click") or (
            source == "windows_uia" and canonical == "click_element"
        )
        return (
            DesktopInputRequest(
                raw_action=raw_action,
                canonical_action=canonical,
                kind="pointer",
                source=source,
                params=norm_params,
                target_name=norm_params.get("name"),
                prefer_uia_pattern=prefer_uia,
            ),
            None,
        )

    if raw_action in _KEYBOARD_ACTION_ALIASES:
        canonical = _KEYBOARD_ACTION_ALIASES[raw_action]

        if canonical in ("type_text", "type", "smart_type", "paste"):
            text = p.get("text")
            if text is None or not isinstance(text, str):
                return None, outcome.ActionResult.failed(
                    canonical,
                    "missing_text",
                    message=outcome.failed(canonical, "Missing required text parameter.", code="missing_text", retry=False),
                    data={"code": "missing_text", "retry": False},
                )
            target_name, err = resolve_target_name(p, allow_element_or_name=(source == "windows_uia"))
            if err:
                return None, outcome.ActionResult.failed(
                    canonical,
                    "invalid_target",
                    message=outcome.failed(canonical, err, code="invalid_target", retry=False),
                    data={"code": "invalid_target", "retry": False},
                )
            default_clear = canonical == "smart_type" or (source == "windows_uia" and canonical == "type_text")
            clear_first = bool(p.get("clear_first", default_clear))
            press_enter = bool(p.get("press_enter", False))
            control_type = p.get("control_type", "Edit" if source == "computer_use" else None)
            return (
                DesktopInputRequest(
                    raw_action=raw_action,
                    canonical_action=canonical,
                    kind="keyboard",
                    source=source,
                    params=p,
                    target_name=target_name,
                    text=text,
                    press_enter=press_enter,
                    clear_first=clear_first,
                    control_type=control_type,
                ),
                None,
            )

        if canonical == "insert_code":
            code = p.get("code") if p.get("code") is not None else p.get("text")
            if code is None or not isinstance(code, str) or not code.strip():
                return None, outcome.ActionResult.failed(
                    canonical,
                    "missing_text",
                    message=outcome.failed(canonical, "No code provided to insert.", code="missing_text", retry=False),
                    data={"code": "missing_text", "retry": False},
                )
            editor = p.get("editor") or p.get("editor_title") or p.get("app_name") or p.get("title")
            return (
                DesktopInputRequest(
                    raw_action=raw_action,
                    canonical_action=canonical,
                    kind="keyboard",
                    source=source,
                    params=p,
                    text=code,
                    clear_first=bool(p.get("clear_first", False)),
                    editor_title=editor,
                    language=p.get("language"),
                ),
                None,
            )

        if canonical == "clear_field":
            return (
                DesktopInputRequest(
                    raw_action=raw_action,
                    canonical_action=canonical,
                    kind="keyboard",
                    source=source,
                    params=p,
                ),
                None,
            )

        if canonical == "press_key":
            raw_key = p.get("key")
            if raw_key is None and source in ("computer_control", "windows_uia"):
                raw_key = p.get("keys") or (p.get("text") if source == "windows_uia" else None)
            if not isinstance(raw_key, str) or not raw_key.strip():
                return None, outcome.ActionResult.failed(
                    canonical,
                    "missing_key",
                    message=outcome.failed(canonical, "Missing required key parameter.", code="missing_key", retry=False),
                    data={"code": "missing_key", "retry": False},
                )
            modifiers = p.get("modifiers")
            if modifiers is not None:
                if not isinstance(modifiers, (list, tuple)) or any(
                    not isinstance(m, str) or not m.strip() for m in modifiers
                ):
                    return None, outcome.ActionResult.failed(
                        canonical,
                        "invalid_modifiers",
                        message=outcome.failed(canonical, "Invalid modifier keys.", code="invalid_modifiers", retry=False),
                        data={"code": "invalid_modifiers", "retry": False},
                    )
                norm_mods = [normalize_key_name(m) for m in modifiers]
            else:
                norm_mods = []
            if "+" in raw_key and not norm_mods:
                parts = [normalize_key_name(part) for part in raw_key.split("+") if part.strip()]
                if not parts:
                    return None, outcome.ActionResult.failed(
                        canonical,
                        "missing_key",
                        message=outcome.failed(canonical, "Missing required key parameter.", code="missing_key", retry=False),
                        data={"code": "missing_key", "retry": False},
                    )
                return (
                    DesktopInputRequest(
                        raw_action=raw_action,
                        canonical_action="hotkey",
                        kind="keyboard",
                        source=source,
                        params=p,
                        keys=parts,
                    ),
                    None,
                )
            return (
                DesktopInputRequest(
                    raw_action=raw_action,
                    canonical_action=canonical,
                    kind="keyboard",
                    source=source,
                    params=p,
                    key=normalize_key_name(raw_key),
                    modifiers=norm_mods,
                ),
                None,
            )

        if canonical == "hotkey":
            raw_keys = p.get("keys") if p.get("keys") is not None else p.get("key")
            if raw_keys is None and source == "windows_uia":
                raw_keys = p.get("text")
            if isinstance(raw_keys, str):
                parts = [normalize_key_name(k) for k in raw_keys.split("+") if k.strip()]
            elif isinstance(raw_keys, (list, tuple)):
                parts = [normalize_key_name(str(k)) for k in raw_keys if isinstance(k, str) and k.strip()]
            else:
                parts = []
            if not parts:
                return None, outcome.ActionResult.failed(
                    canonical,
                    "missing_key",
                    message=outcome.failed(canonical, "Missing required keys parameter.", code="missing_key", retry=False),
                    data={"code": "missing_key", "retry": False},
                )
            return (
                DesktopInputRequest(
                    raw_action=raw_action,
                    canonical_action=canonical,
                    kind="keyboard",
                    source=source,
                    params=p,
                    keys=parts,
                ),
                None,
            )

    return None, outcome.ActionResult(
        status=outcome.STATUS_UNSUPPORTED,
        action=raw_action,
        success=False,
        verified=False,
        message=f"Unsupported desktop input action '{raw_action}'",
        error=f"Sub-action '{raw_action}' not recognized",
        data={"code": "unsupported_action", "retry": False},
    )


class DesktopInputController:
    """Single serialized worker and shared stop token for pointer and keyboard input."""

    def __init__(self):
        self.lock = threading.RLock()
        self.stop = threading.Event()

    def cancel(self) -> None:
        self.stop.set()
        try:
            from actions._pointer import controller as pointer_controller

            pointer_controller.cancel()
        except Exception:
            pass

    def _check_not_cancelled(self, cancel_event: Optional[threading.Event]) -> None:
        if self.stop.is_set() or (cancel_event is not None and cancel_event.is_set()):
            raise DisplayError("cancelled")

    def _check_not_confirming(self) -> None:
        try:
            from core.confirm import has_active_pending

            if has_active_pending():
                raise DisplayError("confirmation_pending")
        except DisplayError:
            raise
        except Exception:
            pass

    def dispatch(
        self,
        action: str,
        params: Optional[dict],
        *,
        cancel_event: Optional[threading.Event] = None,
        source: str = "desktop_input",
        pointer_fn: Optional[Callable[..., outcome.ActionResult]] = None,
    ) -> outcome.ActionResult:
        t0 = time.monotonic()
        req, err_res = normalize_request(action, params, source=source)
        if err_res is not None or req is None:
            return err_res  # type: ignore[return-value]

        if cancel_event is not None and cancel_event.is_set():
            return outcome.ActionResult.failed(
                req.canonical_action,
                "cancelled",
                message=outcome.failed(req.canonical_action, "cancelled", code="cancelled", retry=False),
                data={"code": "cancelled", "retry": False},
                duration_ms=(time.monotonic() - t0) * 1000,
            )

        with self.lock:
            self.stop.clear()
            if cancel_event is not None and cancel_event.is_set():
                return outcome.ActionResult.failed(
                    req.canonical_action,
                    "cancelled",
                    message=outcome.failed(req.canonical_action, "cancelled", code="cancelled", retry=False),
                    data={"code": "cancelled", "retry": False},
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

            if req.kind == "pointer":
                if req.prefer_uia_pattern and req.canonical_action == "click_element":
                    return self._run_uia_click(req, cancel_event, t0)
                if req.canonical_action == "scroll" and req.source == "windows_uia" and req.params.get("element_or_window") is not None:
                    res = windows_uia.scroll(
                        direction=req.params.get("direction", "down"),
                        amount=req.params.get("amount", 3),
                        element_or_window=req.params.get("element_or_window"),
                    )
                    return self._dict_to_action_result("scroll", res, t0)
                if (
                    req.canonical_action in ("move", "click", "click_element", "double_click_element")
                    and windows_uia.is_available()
                ):
                    app_hint = str(req.params.get("app") or req.params.get("app_name") or "").strip()
                    if not app_hint:
                        hint_txt = str(req.params.get("name") or req.params.get("description") or "")
                        m = _APP_HINT_RE.search(hint_txt)
                        if m:
                            app_hint = m.group(1)
                    if app_hint:
                        try:
                            act = windows_uia.get_active_window()
                            cur_title = str(act.get("title") or "").lower()
                            cur_proc = str(act.get("process_name") or "").lower()
                            if app_hint.lower() not in cur_title and app_hint.lower() not in cur_proc:
                                if windows_uia.find_window_by_name(app_hint) is not None:
                                    windows_uia.switch_window(app_hint)
                        except Exception:
                            pass
                fn = pointer_fn or _default_pointer
                return fn(req.canonical_action, req.params, cancel_event)

            return self._run_keyboard(req, cancel_event, pointer_fn, t0)

    def _dict_to_action_result(self, action: str, res: dict, t0: float) -> outcome.ActionResult:
        elapsed = (time.monotonic() - t0) * 1000
        status = res.get("status", "failed")
        if status in ("done", "success"):
            msg = outcome.done(
                action,
                **{k: v for k, v in res.items() if k not in ("status", "element") and v is not None},
            )
            return outcome.ActionResult.done(
                action,
                msg,
                data=res,
                verified=bool(res.get("verified", True)),
                duration_ms=elapsed,
            )
        if status == "unverified":
            reason = res.get("reason", f"{action} could not be verified.")
            return outcome.ActionResult.unverified(
                action,
                outcome.unverified(action, reason, method=res.get("method")),
                data=res,
                duration_ms=elapsed,
            )
        if status == "ambiguous":
            q = res.get("question", "Multiple elements matched.")
            return outcome.ActionResult.ask(action, outcome.ask(action, q), data=res, duration_ms=elapsed)
        reason = res.get("reason", f"{action} failed.")
        return outcome.ActionResult.failed(
            action,
            reason,
            message=outcome.failed(action, reason, retry=False),
            data={**res, "retry": False},
            duration_ms=elapsed,
        )

    def _run_uia_click(
        self,
        req: DesktopInputRequest,
        cancel_event: Optional[threading.Event],
        t0: float,
    ) -> outcome.ActionResult:
        try:
            self._check_not_cancelled(cancel_event)
            self._check_not_confirming()
            res = windows_uia.click_element(
                req.target_name,
                control_type=req.params.get("control_type"),
                window=req.params.get("window"),
            )
            return self._dict_to_action_result("click_element", res, t0)
        except DisplayError as exc:
            return outcome.ActionResult.failed(
                "click_element",
                exc.code,
                message=outcome.failed("click_element", exc.code, code=exc.code, retry=False),
                data={"code": exc.code, "retry": False},
                duration_ms=(time.monotonic() - t0) * 1000,
            )

    def _run_keyboard(
        self,
        req: DesktopInputRequest,
        cancel_event: Optional[threading.Event],
        pointer_fn: Optional[Callable[..., outcome.ActionResult]],
        t0: float,
    ) -> outcome.ActionResult:
        sent = [False]
        kb = get_keyboard_backend()
        action = req.canonical_action

        def mark_sent() -> None:
            sent[0] = True

        def check_guard() -> None:
            self._check_not_cancelled(cancel_event)
            self._check_not_confirming()

        try:
            check_guard()

            if action == "press_key":
                mark_sent()
                kb.send_key(req.key or "", modifiers=req.modifiers, check_fn=check_guard)
                msg = outcome.done("press_key", key=req.key, modifiers=req.modifiers or None)
                return outcome.ActionResult.done(
                    "press_key",
                    msg,
                    data={"key": req.key, "modifiers": req.modifiers or None},
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

            if action == "hotkey":
                mark_sent()
                kb.send_hotkey(req.keys, check_fn=check_guard)
                msg = outcome.done("hotkey", keys="+".join(req.keys))
                return outcome.ActionResult.done(
                    "hotkey",
                    msg,
                    data={"keys": req.keys},
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

            if action == "clear_field":
                mark_sent()
                kb.clear_field(check_fn=check_guard)
                return outcome.ActionResult.done(
                    "clear_field",
                    outcome.done("clear_field"),
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

            if action == "paste":
                mark_sent()
                kb.paste_text(req.text or "", check_fn=check_guard)
                return outcome.ActionResult.done(
                    "paste",
                    outcome.done("paste", length=len(req.text or "")),
                    data={"length": len(req.text or "")},
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

            if action == "insert_code":
                from actions.computer_control import _insert_code

                mark_sent()
                msg = _insert_code(
                    code=req.text or "",
                    editor_title=req.editor_title,
                    language=req.language,
                    clear_first=req.clear_first,
                )
                ok = msg.startswith("Successfully inserted")
                if ok:
                    return outcome.ActionResult.done(
                        "insert_code",
                        msg,
                        data={"length": len(req.text or "")},
                        duration_ms=(time.monotonic() - t0) * 1000,
                    )
                return outcome.ActionResult.failed("insert_code", msg, message=msg, duration_ms=(time.monotonic() - t0) * 1000)

            # Typing actions: type_text, type, smart_type
            if req.source == "windows_uia":
                res = windows_uia.type_text(
                    req.text or "",
                    element_or_name=req.params.get("element_or_name") if req.target_name is None else req.target_name,
                    clear_first=req.clear_first,
                    window=req.params.get("window"),
                )
                return self._dict_to_action_result("type_text", res, t0)

            return self._execute_targeted_typing(req, cancel_event, pointer_fn, kb, check_guard, mark_sent, t0)

        except DisplayError as exc:
            elapsed = (time.monotonic() - t0) * 1000
            if sent[0]:
                return outcome.ActionResult.unverified(
                    action,
                    outcome.unverified(action, exc.code, code=exc.code, retry=False),
                    data={"code": exc.code, "retry": False, "dispatched": True},
                    duration_ms=elapsed,
                )
            return outcome.ActionResult.failed(
                action,
                exc.code,
                message=outcome.failed(action, exc.code, code=exc.code, retry=False),
                data={"code": exc.code, "retry": False, "dispatched": False},
                duration_ms=elapsed,
            )
        except Exception as exc:
            elapsed = (time.monotonic() - t0) * 1000
            return outcome.ActionResult.failed(
                action,
                str(exc),
                message=outcome.failed(action, f"{action} failed: {exc}", retry=False),
                data={"retry": False, "dispatched": sent[0]},
                duration_ms=elapsed,
            )

    def _execute_targeted_typing(
        self,
        req: DesktopInputRequest,
        cancel_event: Optional[threading.Event],
        pointer_fn: Optional[Callable[..., outcome.ActionResult]],
        kb: Any,
        check_guard: Callable[[], None],
        mark_sent: Callable[[], None],
        t0: float,
    ) -> outcome.ActionResult:
        from actions.action_verifier import get_action_verifier
        from actions.ui_tree_manager import get_ui_tree_manager

        target_node = None
        expected_focus = None
        dm = get_display_manager()

        if req.target_name and _SECRET_FIELD_RE.search(req.target_name):
            return outcome.ActionResult.failed(
                req.canonical_action,
                "secret_field_refused",
                message=outcome.failed(
                    req.canonical_action,
                    "Refusing to automate a password, PIN, or secret field.",
                    code="secret_field_refused",
                    retry=False,
                ),
                duration_ms=(time.monotonic() - t0) * 1000,
            )

        if req.target_name:
            fn = pointer_fn or _default_pointer
            clicked = fn(
                "click_element",
                {"name": req.target_name, "control_type": req.control_type, "uia_only": True},
                cancel_event,
            )
            if not clicked.is_success() or "executed" not in (clicked.data or {}):
                if not clicked.is_success():
                    return clicked
                return outcome.ActionResult.failed(
                    req.canonical_action,
                    "target_not_found",
                    message=outcome.failed(
                        req.canonical_action,
                        f"Target '{req.target_name}' could not be focused.",
                        code="target_not_found",
                        retry=False,
                    ),
                    duration_ms=(time.monotonic() - t0) * 1000,
                )
            hit = windows_uia.find_element_at_point(*clicked.data["executed"])
            target_node = get_ui_tree_manager().node_from_wrapper(hit["element"]) if hit and hit.get("element") else None
            if (
                not target_node
                or not target_node.is_focused
                or target_node.name.strip().casefold() != req.target_name.casefold()
            ):
                return outcome.ActionResult.failed(
                    req.canonical_action,
                    "target_changed",
                    message=outcome.failed(
                        req.canonical_action,
                        "Editor lost focus or target mismatch.",
                        code="target_changed",
                        retry=False,
                    ),
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

        try:
            expected_focus = dm.focus()
        except Exception:
            expected_focus = None

        def focus_and_stop_check() -> None:
            check_guard()
            if expected_focus is not None:
                try:
                    if dm.focus() != expected_focus:
                        raise DisplayError("focus_changed")
                except DisplayError:
                    raise
                except Exception:
                    pass

        text = req.text or ""
        if req.target_name and _SECRET_FIELD_RE.search(req.target_name):
            return outcome.ActionResult.failed(
                req.canonical_action,
                "secret_field_refused",
                message=outcome.failed(
                    req.canonical_action,
                    "Refusing to automate a password, PIN, or secret field.",
                    code="secret_field_refused",
                    retry=False,
                ),
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        if target_node and getattr(target_node, "is_password", False):
            return outcome.ActionResult.failed(
                req.canonical_action,
                "secret_field_refused",
                message=outcome.failed(
                    req.canonical_action,
                    "Target field is a password control.",
                    code="secret_field_refused",
                    retry=False,
                ),
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        if not req.target_name and get_ui_tree_manager().has_password_field():
            return outcome.ActionResult.failed(
                req.canonical_action,
                "secret_field_refused",
                message=outcome.failed(
                    req.canonical_action,
                    "A password field is visible on screen.",
                    code="secret_field_refused",
                    retry=False,
                ),
                duration_ms=(time.monotonic() - t0) * 1000,
            )
        use_paste = is_code_or_multiline(text)
        clean_text = normalize_code_text(text) if ("\n" in text or "\r" in text or "```" in text) else text

        if req.clear_first:
            focus_and_stop_check()
            mark_sent()
            kb.clear_field(check_fn=focus_and_stop_check)

        if use_paste:
            focus_and_stop_check()
            mark_sent()
            kb.paste_text(clean_text, check_fn=focus_and_stop_check)
        else:
            focus_and_stop_check()
            mark_sent()
            ok, sent_count, expected_count, err_code = kb.send_unicode(clean_text, check_fn=focus_and_stop_check)
            if not ok:
                return outcome.ActionResult.unverified(
                    req.canonical_action,
                    outcome.unverified(
                        req.canonical_action,
                        f"Unicode input interrupted or short write ({sent_count}/{expected_count} events).",
                        code=err_code or "short_write",
                        retry=False,
                    ),
                    data={"code": err_code or "short_write", "sent": sent_count, "expected": expected_count, "retry": False},
                    duration_ms=(time.monotonic() - t0) * 1000,
                )

        if req.press_enter:
            focus_and_stop_check()
            kb.send_key("enter", check_fn=focus_and_stop_check)

        ver = get_action_verifier().verify_text_input(expected_text=clean_text, target_node=target_node)
        method = "paste" if use_paste else "send_input"
        return outcome.ActionResult(
            status=outcome.STATUS_DONE,
            action=req.canonical_action,
            success=True,
            verified=ver.verified,
            message=outcome.done(
                req.canonical_action,
                length=len(text),
                method=method,
                verified=ver.verified,
            ),
            data={"length": len(text), "method": method},
            duration_ms=(time.monotonic() - t0) * 1000,
        )


controller = DesktopInputController()


def dispatch(
    action: str,
    params: Optional[dict] = None,
    *,
    cancel_event: Optional[threading.Event] = None,
    source: str = "desktop_input",
    pointer_fn: Optional[Callable[..., outcome.ActionResult]] = None,
) -> outcome.ActionResult:
    return controller.dispatch(
        action,
        params,
        cancel_event=cancel_event,
        source=source,
        pointer_fn=pointer_fn,
    )


def cancel_desktop_input() -> None:
    controller.cancel()
