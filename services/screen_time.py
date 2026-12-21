"""
services/screen_time.py — Privacy-preserving local foreground app Screen Time tracker.

- Zero network calls, zero telemetry leaving the machine.
- Polls foreground window about every 5 seconds ONLY while enabled in settings.
- Accumulates seconds per app per local calendar day in SQLite WAL under get_user_data_dir().
"""

from __future__ import annotations

import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger("screen_time")

SAMPLE_INTERVAL_SEC = 5.0
DEFAULT_DAILY_LIMIT_SEC = 6 * 3600  # 6 hours

_FRIENDLY_EXE_NAMES: dict[str, str] = {
    "code.exe": "Visual Studio Code",
    "devenv.exe": "Visual Studio",
    "pycharm64.exe": "PyCharm",
    "cursor.exe": "Cursor",
    "antigravity.exe": "Antigravity",
    "chrome.exe": "Google Chrome",
    "ego.exe": "Ego Browser",
    "ego-browser.exe": "Ego Browser",
    "firefox.exe": "Firefox",
    "msedge.exe": "Microsoft Edge",
    "spotify.exe": "Spotify",
    "discord.exe": "Discord",
    "slack.exe": "Slack",
    "notion.exe": "Notion",
    "obsidian.exe": "Obsidian",
    "figma.exe": "Figma",
    "windowsterminal.exe": "Windows Terminal",
    "wt.exe": "Windows Terminal",
    "powershell.exe": "PowerShell",
    "pwsh.exe": "PowerShell",
    "cmd.exe": "Command Prompt",
    "notepad.exe": "Notepad",
    "explorer.exe": "File Explorer",
    "python.exe": "Python",
    "pythonw.exe": "JARVIS",
}

_IGNORED_EXES = frozenset({"lockapp.exe", "searchhost.exe", "shellexperiencehost.exe", "startmenuexperiencehost.exe"})


def format_duration(seconds: float) -> str:
    """Format duration cleanly as '4h 24m', '36m', or '<1m'."""
    total_sec = max(0, int(round(float(seconds or 0))))
    if total_sec == 0:
        return "0m"
    if total_sec < 60:
        return "<1m"
    mins = total_sec // 60
    hrs, rem_m = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {rem_m}m" if rem_m else f"{hrs}h 0m"
    return f"{rem_m}m"


def _default_db_path() -> Path:
    try:
        from memory.config_manager import get_user_data_dir

        base = get_user_data_dir()
    except Exception:
        base = Path("memory")
    base.mkdir(parents=True, exist_ok=True)
    return base / "screen_time.db"


def _friendly_app_name(exe_name: str, window_title: str = "") -> str:
    low = (exe_name or "").strip().lower()
    if low in _FRIENDLY_EXE_NAMES:
        return _FRIENDLY_EXE_NAMES[low]
    stem = os.path.splitext(exe_name or "")[0].strip()
    if stem:
        return stem.replace("_", " ").replace("-", " ").title()
    clean_title = (window_title or "").strip()
    if clean_title:
        return clean_title[:32]
    return "Unknown App"


def _probe_foreground_app() -> Optional[tuple[str, str, str]]:
    """Return (app_name, exe_name, exe_path) for current foreground window, or None."""
    if sys.platform != "win32":
        return None
    try:
        import ctypes
        from ctypes import wintypes
        import psutil

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return None

        title_buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, title_buf, 256)
        title = title_buf.value or ""

        proc = psutil.Process(int(pid.value))
        exe_name = proc.name() or ""
        if exe_name.lower() in _IGNORED_EXES:
            return None
        try:
            exe_path = proc.exe() or ""
        except Exception:
            exe_path = ""
        app_name = _friendly_app_name(exe_name, title)
        return (app_name, exe_name, exe_path)
    except Exception:
        return None


class ScreenTimeTracker:
    """Local-only foreground usage accumulator persisted to SQLite."""

    _instance: Optional[ScreenTimeTracker] = None
    _inst_lock = threading.Lock()

    def __init__(
        self,
        db_path: Optional[Path] = None,
        enabled_checker: Optional[Callable[[], bool]] = None,
    ):
        self._db_path = Path(db_path) if db_path is not None else _default_db_path()
        self._enabled_checker = enabled_checker
        self._lock = threading.RLock()
        self._running = False
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._cached_limit_sec: Optional[int] = None
        self._summary_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._init_db()

    @classmethod
    def get_instance(cls) -> ScreenTimeTracker:
        with cls._inst_lock:
            if cls._instance is None:
                cls._instance = cls()
            return cls._instance

    def _connect(self, set_wal: bool = False) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=10.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        if set_wal:
            conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_db(self) -> None:
        with self._lock:
            conn = self._connect(set_wal=True)
            try:
                with conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS app_usage (
                            day TEXT NOT NULL,
                            app_name TEXT NOT NULL,
                            exe_name TEXT NOT NULL DEFAULT '',
                            exe_path TEXT NOT NULL DEFAULT '',
                            seconds REAL NOT NULL DEFAULT 0.0,
                            PRIMARY KEY (day, app_name)
                        )
                        """
                    )
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS meta (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL
                        )
                        """
                    )
                    conn.execute(
                        "CREATE INDEX IF NOT EXISTS idx_app_usage_day ON app_usage(day);"
                    )
            finally:
                conn.close()

    def is_enabled(self) -> bool:
        if self._enabled_checker is not None:
            try:
                return bool(self._enabled_checker())
            except Exception:
                return True
        try:
            from memory.config_manager import get_notch_settings

            return bool(get_notch_settings().get("screen_time_enabled", True))
        except Exception:
            return True

    def start(self) -> None:
        with self._lock:
            if not self.is_enabled():
                return
            if self._running and self._thread is not None and self._thread.is_alive():
                return
            self._stop_ev.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                daemon=True,
                name="jarvis-screen-time",
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lock:
            self._running = False
            self._stop_ev.set()
            t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=1.5)
            except Exception:
                pass

    def _run_loop(self) -> None:
        while not self._stop_ev.is_set():
            if self._stop_ev.wait(SAMPLE_INTERVAL_SEC):
                break
            if not self.is_enabled():
                break
            try:
                self.sample_once(SAMPLE_INTERVAL_SEC)
            except Exception as exc:
                logger.debug("Screen time sample error: %s", exc)
        with self._lock:
            self._running = False

    def sample_once(
        self,
        delta_sec: float = SAMPLE_INTERVAL_SEC,
        probe_fn: Optional[Callable[[], Optional[tuple[str, str, str]]]] = None,
    ) -> Optional[str]:
        """Probe foreground app and record delta_sec under today's local date."""
        if not self.is_enabled():
            return None
        info = (probe_fn or _probe_foreground_app)()
        if not info:
            return None
        app_name, exe_name, exe_path = info
        self.record_app_usage(app_name, delta_sec, exe_name=exe_name, exe_path=exe_path)
        return app_name

    def record_app_usage(
        self,
        app_name: str,
        seconds: float,
        day: Optional[str] = None,
        exe_name: str = "",
        exe_path: str = "",
    ) -> None:
        clean_app = (app_name or "").strip()[:80]
        if not clean_app or seconds <= 0:
            return
        day_str = day or date.today().isoformat()
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        """
                        INSERT INTO app_usage (day, app_name, exe_name, exe_path, seconds)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(day, app_name) DO UPDATE SET
                            seconds = app_usage.seconds + excluded.seconds,
                            exe_name = CASE WHEN excluded.exe_name != '' THEN excluded.exe_name ELSE app_usage.exe_name END,
                            exe_path = CASE WHEN excluded.exe_path != '' THEN excluded.exe_path ELSE app_usage.exe_path END
                        """,
                        (day_str, clean_app, str(exe_name or ""), str(exe_path or ""), float(seconds)),
                    )
            finally:
                conn.close()
            self._summary_cache.pop(day_str, None)

    def get_daily_limit_sec(self) -> int:
        with self._lock:
            if self._cached_limit_sec is not None:
                return self._cached_limit_sec
            conn = self._connect()
            try:
                row = conn.execute("SELECT value FROM meta WHERE key = 'daily_limit_sec'").fetchone()
                if row:
                    val = int(float(row["value"]))
                    self._cached_limit_sec = max(600, min(24 * 3600, val))
                    return self._cached_limit_sec
            except Exception:
                pass
            finally:
                conn.close()
            self._cached_limit_sec = DEFAULT_DAILY_LIMIT_SEC
        return DEFAULT_DAILY_LIMIT_SEC

    def set_daily_limit_sec(self, seconds: int) -> int:
        clamped = max(600, min(24 * 3600, int(seconds)))
        with self._lock:
            conn = self._connect()
            try:
                with conn:
                    conn.execute(
                        "INSERT INTO meta (key, value) VALUES ('daily_limit_sec', ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (str(clamped),),
                    )
            finally:
                conn.close()
            self._cached_limit_sec = clamped
            self._summary_cache.clear()
        return clamped

    def get_summary(self, target_day: Optional[date] = None) -> dict[str, Any]:
        ref = target_day or date.today()
        day_str = ref.isoformat()
        now_m = time.monotonic()

        with self._lock:
            cached = self._summary_cache.get(day_str)
            if cached is not None and (now_m - cached[0]) < 2.0:
                return cached[1]
            limit_sec = self.get_daily_limit_sec()
            conn = self._connect()
            try:
                rows = conn.execute(
                    "SELECT app_name, exe_name, exe_path, seconds FROM app_usage WHERE day = ? ORDER BY seconds DESC",
                    (day_str,),
                ).fetchall()

                start_week = ref - timedelta(days=6)
                week_rows = conn.execute(
                    "SELECT day, SUM(seconds) AS total FROM app_usage WHERE day >= ? AND day <= ? GROUP BY day",
                    (start_week.isoformat(), day_str),
                ).fetchall()
            finally:
                conn.close()

        total_sec = sum(float(r["seconds"] or 0.0) for r in rows)
        apps: list[dict[str, Any]] = []
        for r in rows:
            sec = float(r["seconds"] or 0.0)
            pct = (sec * 100.0 / total_sec) if total_sec > 0 else 0.0
            apps.append(
                {
                    "name": r["app_name"],
                    "exe_name": r["exe_name"],
                    "exe_path": r["exe_path"],
                    "seconds": sec,
                    "formatted": format_duration(sec),
                    "percent": round(pct),
                }
            )

        by_day = {r["day"]: float(r["total"] or 0.0) for r in week_rows}
        week: list[dict[str, Any]] = []
        for offset in range(6, -1, -1):
            d = ref - timedelta(days=offset)
            d_str = d.isoformat()
            sec = by_day.get(d_str, 0.0)
            week.append(
                {
                    "day": d_str,
                    "label": d.strftime("%a")[:2],
                    "seconds": sec,
                    "is_today": d == ref,
                }
            )

        remaining_sec = max(0.0, float(limit_sec) - total_sec)
        result = {
            "enabled": self.is_enabled(),
            "date": day_str,
            "total_sec": total_sec,
            "total_formatted": format_duration(total_sec),
            "limit_sec": limit_sec,
            "limit_formatted": format_duration(limit_sec),
            "remaining_sec": remaining_sec,
            "remaining_formatted": format_duration(remaining_sec),
            "apps_count": len(apps),
            "top_app": apps[0] if apps else None,
            "apps": apps,
            "week": week,
        }
        with self._lock:
            self._summary_cache[day_str] = (time.monotonic(), result)
        return result


def get_screen_time_tracker() -> ScreenTimeTracker:
    return ScreenTimeTracker.get_instance()
