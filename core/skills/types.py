"""Unified skill types supporting both TOML/Markdown skills and JARVIS JSON app skills."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List


@dataclass(slots=True)
class SkillStep:
    tool_name: str = ""
    skill_name: str = ""
    arguments_template: str = "{}"
    output_key: str = ""


@dataclass(slots=True)
class SkillManifest:
    """Normalized manifest for TOML, SKILL.md, or JSON skills."""

    name: str
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    source_format: str = "toml"  # "toml" | "markdown" | "json"
    steps: List[SkillStep] = field(default_factory=list)
    required_capabilities: List[str] = field(default_factory=list)
    signature: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    tags: List[str] = field(default_factory=list)
    depends: List[str] = field(default_factory=list)
    user_invocable: bool = True
    disable_model_invocation: bool = False
    markdown_content: str = ""
    raw_data: Dict[str, Any] = field(default_factory=dict)

    def manifest_bytes(self) -> bytes:
        """Canonical byte serialization (excluding signature) for Ed25519 signing/verification."""
        data = {
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "author": self.author,
            "steps": [
                {
                    "tool_name": s.tool_name,
                    "skill_name": s.skill_name,
                    "arguments_template": s.arguments_template,
                    "output_key": s.output_key,
                }
                for s in self.steps
            ],
            "required_capabilities": self.required_capabilities,
            "tags": self.tags,
            "depends": self.depends,
        }
        return json.dumps(data, sort_keys=True).encode("utf-8")


__all__ = ["SkillManifest", "SkillStep"]
