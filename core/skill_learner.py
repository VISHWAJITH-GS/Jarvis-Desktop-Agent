"""
core/skill_learner.py — Procedural memory (learned skills as parameterized JSON tool sequences).

Skills are NEVER generated Python and NEVER exec()'d.
Execution always routes through the normal tool dispatcher so permissions,
confirmations, outcome verification, and undo apply to every step.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from memory.config_manager import get_base_dir, redact_secret

_DEFAULT_SKILLS_DIR = get_base_dir() / "memory" / "skills"


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "_", (name or "").strip().lower()).strip("_")
    return s or "skill"


def _substitute_placeholders(obj: Any, params: dict[str, Any]) -> Any:
    if isinstance(obj, str):
        out = obj
        for k, v in (params or {}).items():
            out = out.replace("{" + str(k) + "}", str(v))
        return out
    if isinstance(obj, dict):
        return {k: _substitute_placeholders(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_substitute_placeholders(v, params) for v in obj]
    return obj


class SkillLearner:
    """Manages learned skills stored as JSON files in memory/skills/."""

    def __init__(self, skills_dir: Optional[Path] = None) -> None:
        self._dir = Path(skills_dir) if skills_dir else _DEFAULT_SKILLS_DIR
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _path_for(self, name: str) -> Path:
        return self._dir / f"{_slugify(name)}.json"

    def save_skill(
        self,
        name: str,
        description: str,
        steps: list[dict[str, Any]],
        trigger_phrases: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_steps: list[dict[str, Any]] = []
        for st in steps:
            if not isinstance(st, dict) or not st.get("tool"):
                continue
            clean_steps.append(
                {
                    "tool": str(st["tool"]),
                    "args": st.get("args", {}) if isinstance(st.get("args"), dict) else {},
                    "expected_status": str(st.get("expected_status", "done")),
                    "condition": st.get("condition"),
                }
            )
        skill = {
            "name": str(name).strip(),
            "description": redact_secret(str(description or "").strip()),
            "trigger_phrases": [redact_secret(str(p).strip()) for p in (trigger_phrases or [name]) if str(p).strip()],
            "steps": clean_steps,
            "created_at": now_iso,
            "success_count": 0,
            "fail_count": 0,
            "consecutive_failures": 0,
            "last_run": None,
            "enabled": True,
            "needs_review": False,
            "version": 1,
            "versions": [],
            "last_error": None,
        }
        with self._lock:
            self._path_for(name).write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
        return skill

    def load_skill(self, name: str) -> Optional[dict[str, Any]]:
        p = self._path_for(name)
        if not p.exists():
            return None
        with self._lock:
            try:
                return json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                return None

    def list_skills(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        with self._lock:
            for p in sorted(self._dir.glob("*.json")):
                try:
                    out.append(json.loads(p.read_text(encoding="utf-8")))
                except Exception:
                    continue
        return out

    def delete_skill(self, name: str) -> bool:
        p = self._path_for(name)
        with self._lock:
            if p.exists():
                p.unlink()
                return True
        return False

    def rename_skill(self, old_name: str, new_name: str) -> bool:
        skill = self.load_skill(old_name)
        if not skill:
            return False
        skill["name"] = str(new_name).strip()
        with self._lock:
            old_p = self._path_for(old_name)
            new_p = self._path_for(new_name)
            new_p.write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
            if old_p.exists() and old_p != new_p:
                old_p.unlink()
        return True

    def set_enabled(self, name: str, enabled: bool) -> bool:
        skill = self.load_skill(name)
        if not skill:
            return False
        skill["enabled"] = bool(enabled)
        with self._lock:
            self._path_for(name).write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
        return True

    def rollback_skill(self, name: str) -> bool:
        skill = self.load_skill(name)
        if not skill or not skill.get("versions"):
            return False
        prev = skill["versions"].pop()
        skill["steps"] = prev.get("steps", skill["steps"])
        skill["version"] = prev.get("version", max(1, int(skill.get("version", 1)) - 1))
        skill["needs_review"] = False
        with self._lock:
            self._path_for(name).write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
        return True

    def detect_skill_candidate(
        self,
        tool_sequence: list[dict[str, Any]],
        mode: str = "ask",
    ) -> Optional[dict[str, Any]]:
        """Propose a skill if >= 3 tool calls all finished 'done'."""
        if str(mode or "ask").lower() == "off":
            return None
        if not tool_sequence or len(tool_sequence) < 3:
            return None
        if not all(str(t.get("status", "")).lower() == "done" for t in tool_sequence):
            return None
        return {
            "steps": [
                {
                    "tool": str(t.get("tool", "")),
                    "args": t.get("args", {}),
                    "expected_status": "done",
                }
                for t in tool_sequence
            ],
            "step_count": len(tool_sequence),
        }

    def match_skills(self, query: str, top_k: int = 3) -> list[dict[str, Any]]:
        """Locally match user intent against trigger phrases and descriptions (max top_k=3)."""
        q = (query or "").strip().lower()
        if not q:
            return []
        q_tokens = set(re.findall(r"\w+", q))
        scored: list[tuple[float, dict[str, Any]]] = []
        for sk in self.list_skills():
            if not sk.get("enabled", True):
                continue
            best = 0.0
            candidates = list(sk.get("trigger_phrases", [])) + [sk.get("description", ""), sk.get("name", "")]
            for cand in candidates:
                c_low = str(cand or "").lower()
                if not c_low:
                    continue
                seq_ratio = difflib.SequenceMatcher(None, q, c_low).ratio()
                c_tokens = set(re.findall(r"\w+", c_low))
                overlap = (len(q_tokens & c_tokens) / max(1, len(q_tokens | c_tokens))) if q_tokens and c_tokens else 0.0
                best = max(best, seq_ratio, overlap)
            if best >= 0.35:
                scored.append((best, sk))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [s[1] for s in scored[:top_k]]

    def run_skill(
        self,
        name: str,
        params: Optional[dict[str, Any]] = None,
        dispatcher: Optional[Callable[[str, dict[str, Any]], Any]] = None,
    ) -> dict[str, Any]:
        """Execute a learned skill step-by-step through the provided dispatcher."""
        skill = self.load_skill(name)
        if not skill:
            return {"ok": False, "error": f"Skill '{name}' not found"}
        if not skill.get("enabled", True):
            return {"ok": False, "error": f"Skill '{name}' is disabled"}
        if dispatcher is None:
            return {"ok": False, "error": "No tool dispatcher provided"}

        now_iso = datetime.now(timezone.utc).isoformat()
        results: list[dict[str, Any]] = []
        was_needs_review = bool(skill.get("needs_review", False))

        for idx, step in enumerate(skill.get("steps", [])):
            tool_name = step.get("tool", "")
            resolved_args = _substitute_placeholders(copy.deepcopy(step.get("args", {})), params or {})
            try:
                res = dispatcher(tool_name, resolved_args)
                if isinstance(res, str):
                    low_res = res.lower()
                    if "status=failed" in low_res:
                        status = "failed"
                    elif "status=blocked" in low_res:
                        status = "blocked"
                    elif "status=denied" in low_res:
                        status = "denied"
                    else:
                        status = "done"
                else:
                    status = getattr(res, "status", None) or (res.get("status") if isinstance(res, dict) else "done")
                results.append({"step": idx, "tool": tool_name, "status": str(status)})
                if str(status).lower() in ("failed", "blocked", "denied"):
                    raise RuntimeError(f"Step {idx} ({tool_name}) returned status={status}")
            except Exception as exc:
                skill["fail_count"] = int(skill.get("fail_count", 0)) + 1
                skill["consecutive_failures"] = int(skill.get("consecutive_failures", 0)) + 1
                skill["last_run"] = now_iso
                skill["last_error"] = {"step": idx, "tool": tool_name, "error": type(exc).__name__, "message": str(exc)}
                if skill["consecutive_failures"] >= 3:
                    skill["needs_review"] = True
                with self._lock:
                    self._path_for(name).write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
                return {
                    "ok": False,
                    "failed_step": idx,
                    "error": str(exc),
                    "needs_review": skill["needs_review"],
                    "results": results,
                }

        skill["success_count"] = int(skill.get("success_count", 0)) + 1
        skill["consecutive_failures"] = 0
        skill["last_run"] = now_iso
        skill["last_error"] = None
        if was_needs_review:
            versions = list(skill.get("versions", []))
            versions.append({"version": skill.get("version", 1), "steps": copy.deepcopy(skill.get("steps", []))})
            skill["versions"] = versions[-3:]
            skill["version"] = int(skill.get("version", 1)) + 1
            skill["needs_review"] = False

        with self._lock:
            self._path_for(name).write_text(json.dumps(skill, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"ok": True, "results": results, "version": skill["version"]}


_default_learner: Optional[SkillLearner] = None
_learner_lock = threading.Lock()


def get_skill_learner() -> SkillLearner:
    global _default_learner
    with _learner_lock:
        if _default_learner is None:
            _default_learner = SkillLearner()
        return _default_learner
