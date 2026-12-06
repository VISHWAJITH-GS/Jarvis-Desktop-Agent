"""
actions/learned_skills.py — Procedural memory tool (list, show, run, rename, delete, enable, disable, export).
"""

from __future__ import annotations

import json

from core import outcome
from core.skill_learner import get_skill_learner


def execute(parameters: dict, player=None, session_memory=None):
    action = str((parameters or {}).get("action", "")).strip().lower()
    name = str((parameters or {}).get("name", "") or "").strip()
    learner = get_skill_learner()

    if action == "list":
        skills = [
            {
                "name": s.get("name"),
                "description": s.get("description"),
                "enabled": s.get("enabled", True),
                "needs_review": s.get("needs_review", False),
                "success_count": s.get("success_count", 0),
            }
            for s in learner.list_skills()
        ]
        return outcome.done("learned_skills", count=len(skills), skills=json.dumps(skills, ensure_ascii=False))

    if not name:
        return outcome.failed("learned_skills", "name is required")

    if action == "show":
        sk = learner.load_skill(name)
        if not sk:
            return outcome.failed("learned_skills", f"Skill '{name}' not found")
        return outcome.done("learned_skills", skill=json.dumps(sk, ensure_ascii=False))

    if action == "export":
        sk = learner.load_skill(name)
        if not sk:
            return outcome.failed("learned_skills", f"Skill '{name}' not found")
        return outcome.done("learned_skills", exported=json.dumps(sk, indent=2, ensure_ascii=False))

    if action == "rename":
        new_name = str((parameters or {}).get("new_name", "") or "").strip()
        if not new_name:
            return outcome.failed("learned_skills", "new_name is required")
        ok = learner.rename_skill(name, new_name)
        return outcome.done("learned_skills", renamed=new_name) if ok else outcome.failed("learned_skills", f"Skill '{name}' not found")

    if action == "delete":
        ok = learner.delete_skill(name)
        return outcome.done("learned_skills", deleted=name) if ok else outcome.failed("learned_skills", f"Skill '{name}' not found")

    if action in ("enable", "disable"):
        ok = learner.set_enabled(name, action == "enable")
        return outcome.done("learned_skills", name=name, enabled=(action == "enable")) if ok else outcome.failed("learned_skills", f"Skill '{name}' not found")

    if action == "run":
        params = parameters.get("params") if isinstance(parameters.get("params"), dict) else {}
        from core.action_loader import execute_action

        res = learner.run_skill(
            name,
            params=params,
            dispatcher=lambda t, a: execute_action(t, a, player=player, session_memory=session_memory),
        )
        if res.get("ok"):
            return outcome.done("learned_skills", name=name, version=res.get("version"))
        return outcome.failed("learned_skills", res.get("error", "Skill execution failed"))

    return outcome.failed("learned_skills", f"Unknown action '{action}'")


TOOL = {
    "name": "learned_skills",
    "description": "Manage and replay learned multi-step skills.",
    "brief": "Manage learned skills (list, show, run, rename, delete, enable, disable, export).",
    "tier": "core",
    "handler": execute,
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["list", "show", "run", "rename", "delete", "enable", "disable", "export"],
                "description": "Action to perform.",
            },
            "name": {"type": "STRING", "description": "Skill name."},
            "new_name": {"type": "STRING", "description": "New skill name for rename."},
            "params": {"type": "OBJECT", "description": "Optional placeholder parameters for run."},
        },
        "required": ["action"],
    },
}
