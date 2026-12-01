"""Execution state machine, task records, and verification status models for operative agents."""

from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Optional


class AgentExecutionState(str, Enum):
    IDLE = "IDLE"
    UNDERSTANDING = "UNDERSTANDING"
    PLANNING = "PLANNING"
    READY = "READY"
    EXECUTING = "EXECUTING"
    WAITING_FOR_TOOL = "WAITING_FOR_TOOL"
    RECOVERING = "RECOVERING"
    VERIFYING = "VERIFYING"
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    AWAITING_CONFIRMATION = "AWAITING_CONFIRMATION"
    CANCELLED = "CANCELLED"


class FinalTaskStatus(str, Enum):
    COMPLETED = "COMPLETED"
    PARTIALLY_COMPLETED = "PARTIALLY_COMPLETED"
    BLOCKED = "BLOCKED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class ToolExecutionStatus(str, Enum):
    REQUESTED = "REQUESTED"
    ACCEPTED = "ACCEPTED"
    EXECUTED = "EXECUTED"
    FAILED = "FAILED"
    TIMED_OUT = "TIMED_OUT"
    VERIFIED = "VERIFIED"
    DENIED = "DENIED"
    EMPTY = "EMPTY"


@dataclass
class ToolEvidence:
    step: int
    tool: str
    args: dict[str, Any]
    status: ToolExecutionStatus
    message: str
    duration_ms: float = 0.0
    retries: int = 0
    verified: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class TaskExecutionRecord:
    task_id: str
    agent_name: str
    objective: str
    expected_outcome: str = ""
    state: AgentExecutionState = AgentExecutionState.IDLE
    planned_steps: list[str] = field(default_factory=list)
    completed_steps: list[str] = field(default_factory=list)
    failed_steps: list[str] = field(default_factory=list)
    evidence: list[ToolEvidence] = field(default_factory=list)
    verification_result: str = ""
    final_status: Optional[FinalTaskStatus] = None
    current_step: int = 0
    total_steps: int = 0
    active_tool: str = ""
    last_tool_result: str = ""
    retry_count: int = 0
    last_error: str = ""
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "agent_name": self.agent_name,
            "objective": self.objective,
            "expected_outcome": self.expected_outcome,
            "state": self.state.value,
            "planned_steps": list(self.planned_steps),
            "completed_steps": list(self.completed_steps),
            "failed_steps": list(self.failed_steps),
            "evidence": [e.to_dict() for e in self.evidence],
            "verification_result": self.verification_result,
            "final_status": self.final_status.value if self.final_status else None,
            "current_step": self.current_step,
            "total_steps": self.total_steps,
            "active_tool": self.active_tool,
            "last_tool_result": self.last_tool_result,
            "retry_count": self.retry_count,
            "last_error": self.last_error,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
        }
