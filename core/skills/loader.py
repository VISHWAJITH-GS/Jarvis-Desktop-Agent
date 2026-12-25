"""Unified skill loader for TOML, SKILL.md, and JARVIS JSON skills with Ed25519 verification."""

from __future__ import annotations

import json
import logging
import tomllib
from pathlib import Path
from typing import Any, Dict, List, Optional

import yaml

from core.capability_policy import CapabilityPolicy, get_default_capability_policy
from core.signing import verify_b64
from core.skills.types import SkillManifest, SkillStep

logger = logging.getLogger(__name__)


def _parse_frontmatter(text: str) -> tuple[Dict[str, Any], str]:
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    fm = yaml.safe_load(parts[1]) or {}
    return (fm if isinstance(fm, dict) else {}), parts[2].strip()


def _verify_manifest_signature(
    manifest: SkillManifest,
    *,
    public_key: Optional[bytes],
    require_signature: bool,
) -> None:
    if not manifest.signature:
        if require_signature:
            raise ValueError(f"Skill '{manifest.name}' is unsigned and signatures are required")
        if public_key is not None:
            logger.warning("Skill '%s' is unsigned; allowing local unsigned skill", manifest.name)
        return
    if public_key is None:
        if require_signature:
            raise ValueError(f"Skill '{manifest.name}' has a signature but no public key was provided")
        return
    if not verify_b64(manifest.manifest_bytes(), manifest.signature, public_key):
        raise ValueError(f"Invalid Ed25519 signature for skill '{manifest.name}'")


def load_toml_skill(
    path: str | Path,
    *,
    public_key: Optional[bytes] = None,
    require_signature: bool = False,
) -> SkillManifest:
    p = Path(path)
    with p.open("rb") as fh:
        data = tomllib.load(fh)
    sk = data.get("skill", data)
    steps = [
        SkillStep(
            tool_name=str(s.get("tool_name", "")),
            skill_name=str(s.get("skill_name", "")),
            arguments_template=str(s.get("arguments_template", "{}")),
            output_key=str(s.get("output_key", "")),
        )
        for s in sk.get("steps", [])
    ]
    manifest = SkillManifest(
        name=str(sk.get("name", p.stem)),
        version=str(sk.get("version", "0.1.0")),
        description=str(sk.get("description", "")),
        author=str(sk.get("author", "")),
        source_format="toml",
        steps=steps,
        required_capabilities=list(sk.get("required_capabilities", [])),
        signature=str(sk.get("signature", "")),
        metadata=dict(sk.get("metadata", {})),
        tags=list(sk.get("tags", [])),
        depends=list(sk.get("depends", [])),
        user_invocable=bool(sk.get("user_invocable", True)),
        disable_model_invocation=bool(sk.get("disable_model_invocation", False)),
        raw_data=data,
    )
    _verify_manifest_signature(manifest, public_key=public_key, require_signature=require_signature)
    return manifest


def load_json_skill(
    path: str | Path,
    *,
    public_key: Optional[bytes] = None,
    require_signature: bool = False,
) -> SkillManifest:
    p = Path(path)
    data = json.loads(p.read_text(encoding="utf-8"))
    steps = [
        SkillStep(
            tool_name=str(s.get("tool_name", s.get("action", ""))),
            skill_name=str(s.get("skill_name", "")),
            arguments_template=json.dumps(s.get("args", {})) if isinstance(s.get("args"), dict) else str(s.get("arguments_template", "{}")),
            output_key=str(s.get("output_key", "")),
        )
        for s in data.get("steps", [])
        if isinstance(s, dict)
    ]
    manifest = SkillManifest(
        name=str(data.get("name", data.get("app", p.stem))),
        version=str(data.get("version", "0.1.0")),
        description=str(data.get("description", "")),
        author=str(data.get("author", "")),
        source_format="json",
        steps=steps,
        required_capabilities=list(data.get("required_capabilities", [])),
        signature=str(data.get("signature", "")),
        metadata=dict(data.get("metadata", {})),
        tags=list(data.get("tags", [])),
        depends=list(data.get("depends", [])),
        raw_data=data,
    )
    _verify_manifest_signature(manifest, public_key=public_key, require_signature=require_signature)
    return manifest


def load_markdown_skill(path: str | Path) -> SkillManifest:
    p = Path(path)
    text = p.read_text(encoding="utf-8")
    fm, body = _parse_frontmatter(text)
    return SkillManifest(
        name=str(fm.get("name", p.parent.name if p.name.upper() == "SKILL.MD" else p.stem)),
        version=str(fm.get("version", "0.1.0")),
        description=str(fm.get("description", "")),
        author=str(fm.get("author", "")),
        source_format="markdown",
        required_capabilities=list(fm.get("required_capabilities", [])),
        tags=list(fm.get("tags", [])),
        depends=list(fm.get("depends", [])),
        user_invocable=bool(fm.get("user_invocable", True)),
        disable_model_invocation=bool(fm.get("disable_model_invocation", False)),
        markdown_content=body,
        raw_data=fm,
    )


class UnifiedSkillRegistry:
    """Discovers and manages both TOML/Markdown skills and JARVIS JSON application skills."""

    def __init__(
        self,
        *,
        public_key: Optional[bytes] = None,
        require_signature: bool = False,
        capability_policy: Optional[CapabilityPolicy] = None,
    ) -> None:
        self._public_key = public_key
        self._require_signature = require_signature
        self._policy = capability_policy or get_default_capability_policy()
        self._skills: Dict[str, SkillManifest] = {}

    def discover(self, directories: Optional[List[Path]] = None) -> Dict[str, SkillManifest]:
        base = Path(__file__).resolve().parent.parent.parent / "skills"
        dirs = directories or [base / "data", base / "application_skills"]
        for d in dirs:
            if not d.exists():
                continue
            for toml_file in sorted(d.glob("*.toml")):
                m = load_toml_skill(toml_file, public_key=self._public_key, require_signature=self._require_signature)
                self._skills.setdefault(m.name, m)
            for json_file in sorted(d.glob("*.json")):
                m = load_json_skill(json_file, public_key=self._public_key, require_signature=self._require_signature)
                self._skills.setdefault(m.name, m)
            for md_file in sorted(d.rglob("SKILL.md")):
                m = load_markdown_skill(md_file)
                self._skills.setdefault(m.name, m)
        return dict(self._skills)

    def can_execute(self, skill_name: str, agent_id: str = "_default") -> bool:
        manifest = self._skills.get(skill_name)
        if manifest is None:
            return False
        for cap in manifest.required_capabilities:
            if not self._policy.check(agent_id, cap, skill_name):
                return False
        return True

    def list_skills(self) -> List[SkillManifest]:
        return list(self._skills.values())

    def get(self, name: str) -> Optional[SkillManifest]:
        return self._skills.get(name)


__all__ = [
    "UnifiedSkillRegistry",
    "load_json_skill",
    "load_markdown_skill",
    "load_toml_skill",
]
