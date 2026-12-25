"""Local-only structured JSONL turn tracer with secret redaction and rotation."""

from __future__ import annotations

import json
import re
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any

_SECRET_RE = re.compile(r"(AIza[0-9A-Za-z_-]{20,}|sk-[0-9A-Za-z]{20,}|Bearer\s+[0-9A-Za-z._-]+)")


def redact_secrets(text: str) -> str:
    try:
        from core.safety_redact import redact

        return redact(text)
    except Exception:
        redacted = _SECRET_RE.sub("[REDACTED]", text)
        try:
            from memory.config_manager import redact_secret

            redacted = redact_secret(redacted)
        except Exception:
            pass
        return redacted


@dataclass
class TurnTrace:
    turn_id: str
    engine: str
    model_rung: str = ""
    latency_ms: float = 0.0
    payload_chars: int = 0
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    key_index: int | None = None
    pool: str = ""
    timestamp: float = field(default_factory=time.time)


class LocalTracer:
    def __init__(self, log_path: Path, max_bytes: int = 1_000_000):
        self.log_path = log_path
        self.max_bytes = max_bytes
        self._lock = Lock()

    def record(self, trace: TurnTrace) -> None:
        line = redact_secrets(json.dumps(asdict(trace), default=str)) + "\n"
        with self._lock:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            if self.log_path.exists() and self.log_path.stat().st_size + len(line.encode("utf-8")) > self.max_bytes:
                rotated = self.log_path.with_suffix(self.log_path.suffix + ".1")
                if rotated.exists():
                    rotated.unlink()
                self.log_path.rename(rotated)
            with self.log_path.open("a", encoding="utf-8") as fh:
                fh.write(line)
