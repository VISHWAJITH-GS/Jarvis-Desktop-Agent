"""Pure Python domain core: ActionResult and status constants (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

STATUS_PENDING = "pending"
STATUS_STARTED = "started"
STATUS_DONE = "done"
STATUS_FAILED = "failed"
STATUS_UNVERIFIED = "unverified"
STATUS_NEEDS_CONFIRMATION = "needs_confirmation"
STATUS_UNSUPPORTED = "unsupported"
STATUS_BLOCKED = "blocked"

VERDICT_VERIFIED = "verified"
VERDICT_MISMATCH = "mismatch"
VERDICT_MISINTERPRETED = "misinterpreted"
VERDICT_WRONG_TARGET = "wrong_target"
VERDICT_NOT_DONE = "not_done"
VERDICT_UNVERIFIABLE = "unverifiable"

ALLOWED_VERDICTS = {
    VERDICT_VERIFIED,
    VERDICT_MISMATCH,
    VERDICT_MISINTERPRETED,
    VERDICT_WRONG_TARGET,
    VERDICT_NOT_DONE,
    VERDICT_UNVERIFIABLE,
}

ALLOWED_STATUSES = {
    STATUS_PENDING,
    STATUS_STARTED,
    STATUS_DONE,
    STATUS_FAILED,
    STATUS_UNVERIFIED,
    STATUS_NEEDS_CONFIRMATION,
    STATUS_UNSUPPORTED,
    STATUS_BLOCKED,
}

DONE = "done"
UNVERIFIED = "unverified"
FAILED = "failed"
ASK = "ask"
STARTED = "started"
BLOCKED = "blocked"


@dataclass
class ActionResult:
    """Authoritative structured result contract for all JARVIS tool executions."""

    status: str
    action: str
    success: bool
    verified: bool
    message: str = ""
    data: dict = field(default_factory=dict)
    error: Optional[str] = None
    duration_ms: float = 0.0
    evidence: Optional[str] = None
    attempted: bool = True

    def __post_init__(self):
        if not self.evidence and self.message:
            self.evidence = self.message
        if self.status not in ALLOWED_STATUSES:
            if self.status in ("ask", "confirm"):
                self.status = STATUS_NEEDS_CONFIRMATION
            elif self.status in ("success", "ok", "completed"):
                self.status = STATUS_DONE
            elif self.status in ("error", "crash"):
                self.status = STATUS_FAILED
            else:
                self.status = STATUS_UNSUPPORTED

    def is_success(self) -> bool:
        """Returns True if the outcome completed successfully and verified."""
        return self.success and self.status == STATUS_DONE

    @classmethod
    def done(
        cls,
        action: str,
        message: str = "",
        *,
        data: Optional[dict] = None,
        evidence: Optional[str] = None,
        duration_ms: float = 0.0,
        verified: bool = True,
    ) -> "ActionResult":
        return cls(
            status=STATUS_DONE,
            action=action,
            success=True,
            verified=bool(verified),
            message=message,
            data=data or {},
            evidence=evidence,
            duration_ms=duration_ms,
        )

    @classmethod
    def unverified(
        cls,
        action: str,
        message: str = "",
        *,
        data: Optional[dict] = None,
        evidence: Optional[str] = None,
        duration_ms: float = 0.0,
    ) -> "ActionResult":
        return cls(
            status=STATUS_UNVERIFIED,
            action=action,
            success=False,
            verified=False,
            message=message,
            data=data or {},
            evidence=evidence,
            duration_ms=duration_ms,
        )

    @classmethod
    def failed(
        cls, action: str, error: str = "", *, message: str = "", data: Optional[dict] = None, duration_ms: float = 0.0
    ) -> "ActionResult":
        return cls(
            status=STATUS_FAILED,
            action=action,
            success=False,
            verified=False,
            message=message or error,
            error=error or message,
            data=data or {},
            duration_ms=duration_ms,
        )

    @classmethod
    def started(
        cls, action: str, message: str = "", *, data: Optional[dict] = None, duration_ms: float = 0.0
    ) -> "ActionResult":
        return cls(
            status=STATUS_STARTED,
            action=action,
            success=True,
            verified=False,
            message=message,
            data=data or {},
            duration_ms=duration_ms,
        )

    @classmethod
    def needs_confirmation(cls, action: str, message: str = "", *, data: Optional[dict] = None) -> "ActionResult":
        return cls(
            status=STATUS_NEEDS_CONFIRMATION,
            action=action,
            success=False,
            verified=False,
            message=message,
            data=data or {},
        )

    @classmethod
    def ask(cls, action: str, message: str = "", *, data: Optional[dict] = None) -> "ActionResult":
        return cls.needs_confirmation(action, message, data=data)

    @classmethod
    def blocked(cls, action: str, message: str = "", *, data: Optional[dict] = None) -> "ActionResult":
        return cls(
            status=STATUS_BLOCKED, action=action, success=False, verified=False, message=message, data=data or {}
        )

    def to_speech_text(self) -> str:
        if self.message:
            return self.message
        if self.status == STATUS_FAILED:
            return f"Action '{self.action}' failed: {self.error or 'unknown failure.'}"
        return self.error or self.status


def normalize_legacy_return(raw: Any, action: str) -> tuple[ActionResult, bool]:
    """Convert legacy str/dict returns into ActionResult without inferring 'done'.

    Returns (ActionResult, is_legacy). Never infers 'done' from a raw string.
    """
    if isinstance(raw, ActionResult):
        return raw, False
    if isinstance(raw, dict):
        if "status" in raw and raw["status"] in ALLOWED_STATUSES:
            return ActionResult(
                status=raw["status"],
                action=action,
                success=bool(raw.get("success", False)),
                verified=bool(raw.get("verified", False)),
                message=str(raw.get("message", "")),
                data=raw.get("data", {}) if isinstance(raw.get("data"), dict) else {},
                error=raw.get("error"),
                evidence=raw.get("evidence"),
            ), True
        return ActionResult.unverified(action, str(raw), data=raw), True
    return ActionResult.unverified(action, "" if raw is None else str(raw)), True
