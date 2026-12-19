"""Monotonic turn stage timers with async SQLite persistence and HUD telemetry."""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

TURN_STAGES = (
    "vad_end",
    "stt_final",
    "route_done",
    "llm_first_token",
    "tool_done",
    "tts_first_audio",
    "playback_start",
)

_DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "memory" / "turn_timings.db"


@dataclass
class TurnTimingRecord:
    turn_id: str
    stages_ns: dict[str, int] = field(default_factory=dict)
    created_wall_ts: float = field(default_factory=time.time)

    def mark(self, stage: str, ts_ns: Optional[int] = None) -> None:
        if stage not in TURN_STAGES:
            raise ValueError(f"Unknown turn stage: {stage!r}")
        if stage not in self.stages_ns:
            self.stages_ns[stage] = ts_ns if ts_ns is not None else time.monotonic_ns()

    def delta_ms(self, start_stage: str, end_stage: str) -> Optional[float]:
        t0 = self.stages_ns.get(start_stage)
        t1 = self.stages_ns.get(end_stage)
        if t0 is None or t1 is None:
            return None
        return max(0.0, (t1 - t0) / 1_000_000.0)

    def summary_ms(self) -> dict[str, Optional[float]]:
        return {
            "vad_to_stt_ms": self.delta_ms("vad_end", "stt_final"),
            "stt_to_route_ms": self.delta_ms("stt_final", "route_done"),
            "route_to_llm_ms": self.delta_ms("route_done", "llm_first_token"),
            "llm_to_tool_ms": self.delta_ms("llm_first_token", "tool_done"),
            "tool_to_tts_ms": self.delta_ms("tool_done", "tts_first_audio"),
            "tts_to_playback_ms": self.delta_ms("tts_first_audio", "playback_start"),
            "vad_to_playback_ms": self.delta_ms("vad_end", "playback_start"),
        }


class TurnTimerStore:
    """Thread-safe monotonic turn stage tracker with SQLite persistence and HUD emit."""

    def __init__(self, db_path: Optional[Path] = None, emit_hud: bool = True):
        self.db_path = Path(db_path) if db_path else _DEFAULT_DB_PATH
        self.emit_hud = emit_hud
        self._lock = threading.Lock()
        self._active: dict[str, TurnTimingRecord] = {}
        self._db_initialized = False

    def _ensure_db(self) -> None:
        if self._db_initialized:
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self.db_path) as conn:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS turn_timings (
                    turn_id TEXT PRIMARY KEY,
                    created_wall_ts REAL NOT NULL,
                    vad_end_ns INTEGER,
                    stt_final_ns INTEGER,
                    route_done_ns INTEGER,
                    llm_first_token_ns INTEGER,
                    tool_done_ns INTEGER,
                    tts_first_audio_ns INTEGER,
                    playback_start_ns INTEGER,
                    vad_to_playback_ms REAL
                )
                """
            )
            conn.commit()
        self._db_initialized = True

    def mark(self, turn_id: str, stage: str, ts_ns: Optional[int] = None) -> TurnTimingRecord:
        with self._lock:
            if len(self._active) > 128:
                cutoff = time.time() - 120.0
                stale = [k for k, v in self._active.items() if v.created_wall_ts < cutoff]
                for k in stale:
                    self._active.pop(k, None)
            rec = self._active.get(turn_id)
            if rec is None:
                rec = TurnTimingRecord(turn_id=turn_id)
                self._active[turn_id] = rec
            rec.mark(stage, ts_ns=ts_ns)
            return rec

    def finish(self, turn_id: str, persist: bool = True) -> Optional[TurnTimingRecord]:
        with self._lock:
            rec = self._active.pop(turn_id, None)
        if rec is None:
            return None
        if persist:
            self._persist_record(rec)
        if self.emit_hud:
            self._emit_to_hud(rec)
        return rec

    def _persist_record(self, rec: TurnTimingRecord) -> None:
        self._ensure_db()
        s = rec.stages_ns
        total_ms = rec.delta_ms("vad_end", "playback_start")
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO turn_timings (
                    turn_id, created_wall_ts,
                    vad_end_ns, stt_final_ns, route_done_ns,
                    llm_first_token_ns, tool_done_ns, tts_first_audio_ns,
                    playback_start_ns, vad_to_playback_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec.turn_id,
                    rec.created_wall_ts,
                    s.get("vad_end"),
                    s.get("stt_final"),
                    s.get("route_done"),
                    s.get("llm_first_token"),
                    s.get("tool_done"),
                    s.get("tts_first_audio"),
                    s.get("playback_start"),
                    total_ms,
                ),
            )
            conn.commit()

    def _emit_to_hud(self, rec: TurnTimingRecord) -> None:
        try:
            from core.telemetry_service import get_event_bus

            bus = get_event_bus()
            summary = rec.summary_ms()
            payload: dict[str, Any] = {
                "turn_id": rec.turn_id,
                **{k: v for k, v in summary.items() if v is not None},
            }
            bus.response_perf_updated.emit(payload)
        except Exception:
            pass

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        self._ensure_db()
        with sqlite3.connect(self.db_path) as conn:
            conn.row_factory = sqlite3.Row
            rows = conn.execute(
                "SELECT * FROM turn_timings ORDER BY created_wall_ts DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]


_GLOBAL_STORE: Optional[TurnTimerStore] = None
_STORE_LOCK = threading.Lock()


def get_turn_timer_store() -> TurnTimerStore:
    global _GLOBAL_STORE
    if _GLOBAL_STORE is None:
        with _STORE_LOCK:
            if _GLOBAL_STORE is None:
                _GLOBAL_STORE = TurnTimerStore()
    return _GLOBAL_STORE
