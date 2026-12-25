"""AgentManager: CRUD, safe import/export, run logs, and LLM-drafted spec validation."""

from __future__ import annotations

import logging
import tomllib
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Optional

from core.agents.spec import (
    AgentSpec,
    discover_agent_specs,
    load_agent_spec,
    serialize_spec_toml,
    validate_agent_name,
    validate_spec_dict,
)
from core.agents.state_store import AgentStateStore
from core.risk_tiers import RiskTier, get_action_tier

logger = logging.getLogger(__name__)

_SENSITIVE_FILENAMES = (".env", "api_keys.json", "credentials", "id_rsa")
_SENSITIVE_SUFFIXES = (".pem", ".key", ".pfx", ".p12")
MAX_IMPORT_BYTES = 64 * 1024


def _is_safe_import_path(path: Path) -> bool:
    """Reject absolute paths, symlinks, path traversal, non-TOML files, and sensitive credential paths."""
    if path.is_absolute() or path.is_symlink():
        return False
    if ".." in path.parts:
        return False
    name_lower = path.name.lower()
    if any(tok in name_lower for tok in _SENSITIVE_FILENAMES):
        return False
    if path.suffix.lower() in _SENSITIVE_SUFFIXES:
        return False
    if path.suffix.lower() != ".toml":
        return False
    return True


def discover_registered_tools() -> set[str]:
    """Return the set of currently registered action and plugin tool names."""
    names: set[str] = set()
    try:
        from core.action_loader import get_default_registry

        reg = get_default_registry()
        for decl in reg.get_tool_declarations():
            n = str(decl.get("name", "")).strip()
            if n:
                names.add(n)
    except Exception as exc:
        logger.debug("ActionRegistry discovery skipped: %s", exc)

    try:
        from core.plugin_loader import discover_plugins

        plugins_dir = Path(__file__).resolve().parent.parent.parent / "plugins"
        if plugins_dir.exists():
            pr = discover_plugins(plugins_dir, core_tool_names=names, logger=lambda _m: None)
            for decl in pr.get_tool_declarations():
                n = str(decl.get("name", "")).strip()
                if n:
                    names.add(n)
    except Exception as exc:
        logger.debug("PluginRegistry discovery skipped: %s", exc)

    return names


class AgentManager:
    """Manages declarative AgentSpec files and persisted agent state/logs."""

    def __init__(
        self,
        specs_dir: Optional[Path] = None,
        state_store: Optional[AgentStateStore] = None,
    ) -> None:
        self.specs_dir = (
            Path(specs_dir)
            if specs_dir is not None
            else (Path(__file__).resolve().parent.parent.parent / "agents" / "specs")
        )
        self.specs_dir.mkdir(parents=True, exist_ok=True)
        self.state_store = state_store or AgentStateStore()

    def _spec_path(self, name: str) -> Path:
        safe_name = validate_agent_name(name)
        root = self.specs_dir.resolve()
        candidate = (root / f"{safe_name}.toml").resolve()
        if candidate.parent != root:
            raise ValueError(f"Unsafe agent spec path for {name!r}")
        return candidate

    def list_specs(self, include_disabled: bool = True) -> list[AgentSpec]:
        specs = list(discover_agent_specs(self.specs_dir).values())
        if not include_disabled:
            specs = [s for s in specs if s.enabled]
        return specs

    def get_spec(self, name: str) -> Optional[AgentSpec]:
        try:
            path = self._spec_path(name)
        except ValueError:
            return None
        if not path.exists():
            return None
        return load_agent_spec(path)

    def _find_case_collision(self, name: str) -> Optional[Path]:
        target_lower = name.lower()
        for existing in self.specs_dir.glob("*.toml"):
            if existing.stem.lower() == target_lower:
                return existing
        return None

    def create_spec(self, spec: AgentSpec, *, overwrite: bool = False) -> AgentSpec:
        validated = validate_spec_dict(asdict(spec))
        path = self._spec_path(validated.name)
        collision = self._find_case_collision(validated.name)
        if (path.exists() or collision is not None) and not overwrite:
            raise FileExistsError(f"Agent '{validated.name}' already exists (case-insensitive collision).")
        if collision is not None and collision != path and overwrite:
            collision.unlink()
        path.write_text(serialize_spec_toml(validated), encoding="utf-8")
        return validated

    def update_spec(self, name: str, **updates: Any) -> AgentSpec:
        current = self.get_spec(name)
        if current is None:
            raise FileNotFoundError(f"Agent '{name}' not found.")
        data = asdict(current)
        data.pop("extra", None)
        for key, val in updates.items():
            if key in data and val is not None:
                if key in ("allowed_tools", "connectors") and isinstance(val, tuple):
                    val = list(val)
                data[key] = val
        if isinstance(data.get("allowed_tools"), tuple):
            data["allowed_tools"] = list(data["allowed_tools"])
        if isinstance(data.get("connectors"), tuple):
            data["connectors"] = list(data["connectors"])
        data["name"] = current.name
        updated = validate_spec_dict(data)
        self._spec_path(current.name).write_text(serialize_spec_toml(updated), encoding="utf-8")
        return updated

    def delete_spec(self, name: str) -> bool:
        path = self._spec_path(name)
        if not path.exists():
            return False
        path.unlink()
        self.state_store.delete_state(validate_agent_name(name))
        return True

    def set_enabled(self, name: str, enabled: bool) -> AgentSpec:
        return self.update_spec(name, enabled=bool(enabled))

    def duplicate_spec(self, source_name: str, new_name: str, *, enabled: bool = False) -> AgentSpec:
        src = self.get_spec(source_name)
        if src is None:
            raise FileNotFoundError(f"Agent '{source_name}' not found.")
        safe_new = validate_agent_name(new_name)
        data = asdict(src)
        data.pop("extra", None)
        data["name"] = safe_new
        data["memory_namespace"] = safe_new
        data["allowed_tools"] = list(src.allowed_tools)
        data["connectors"] = list(src.connectors)
        data["enabled"] = bool(enabled)
        dup = validate_spec_dict(data)
        return self.create_spec(dup, overwrite=False)

    def export_spec(self, name: str) -> str:
        spec = self.get_spec(name)
        if spec is None:
            raise FileNotFoundError(f"Agent '{name}' not found.")
        return serialize_spec_toml(spec)

    def import_spec(
        self,
        toml_text: str,
        *,
        source_path: Optional[Path] = None,
        overwrite: bool = False,
        signature_b64: str = "",
        public_key: Optional[bytes] = None,
        require_signature: bool = False,
    ) -> AgentSpec:
        """Import a TOML spec, enforce size cap, reject unsafe paths/symlinks, verify optional Ed25519 signature, and force enabled=False."""
        if len(toml_text.encode("utf-8")) > MAX_IMPORT_BYTES:
            raise ValueError(f"Imported spec exceeds maximum size of {MAX_IMPORT_BYTES} bytes.")
        if source_path is not None and not _is_safe_import_path(Path(source_path)):
            raise ValueError(f"Rejected unsafe import path: {source_path}")
        if signature_b64 or require_signature:
            if not signature_b64 or public_key is None:
                raise ValueError("Ed25519 signature and public_key are required for signed agent import.")
            from core.signing import verify_b64

            if not verify_b64(toml_text.encode("utf-8"), signature_b64, public_key):
                raise ValueError("Invalid Ed25519 signature on imported agent spec.")
        raw = tomllib.loads(toml_text)
        if not isinstance(raw, dict):
            raise ValueError("Imported spec must be a TOML table.")
        # Imported specs are always disabled by default until explicitly reviewed & enabled.
        raw["enabled"] = False
        spec = validate_spec_dict(raw)
        return self.create_spec(spec, overwrite=overwrite)

    def get_logs(self, name: str, limit: int = 20) -> list[dict[str, Any]]:
        safe_name = validate_agent_name(name)
        return self.state_store.get_runs(safe_name, limit=limit)

    def draft_spec_from_description(
        self,
        description: str,
        *,
        name: Optional[str] = None,
        registered_tools: Optional[set[str]] = None,
        engine_fn: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    ) -> dict[str, Any]:
        """Draft a minimal-privilege AgentSpec from plain-language description without saving."""
        clean_desc = str(description or "").strip()
        if not clean_desc:
            raise ValueError("Description cannot be empty.")

        available = registered_tools if registered_tools is not None else discover_registered_tools()
        tools_preview = ", ".join(sorted(available)[:80])

        prompt = (
            "Draft a minimal-privilege, goal-oriented operative agent spec as JSON.\n"
            f"User request: {clean_desc}\n"
            f"Available registered tools: [{tools_preview}]\n"
            "Rules:\n"
            "- Choose ONLY the minimum necessary tools from Available registered tools "
            "(e.g. web_search/deep_research for research, open_app for launching apps, sandboxed_shell for cmd).\n"
            "- Never invent tool names.\n"
            "- Output JSON with keys: name, description, goal, steps (ordered list of 2-5 short action steps), "
            "allowed_tools, connectors, model_tier (fast|default|smart), schedule, "
            "output (hud_notification|speak|both|silent)."
        )

        draft: Optional[dict[str, Any]] = None
        if engine_fn is not None:
            draft = engine_fn(prompt)
        else:
            try:
                from core import gemini

                draft = gemini.as_json(prompt, tier=gemini.FAST, key_role="worker")
            except Exception as exc:
                logger.warning("Gemini draft failed, using fallback: %s", exc)

        if not isinstance(draft, dict):
            draft = {}

        raw_name = name or draft.get("name") or "custom_agent"
        safe_name = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(raw_name).strip())
        if not safe_name or not safe_name[0].isalnum():
            safe_name = "custom_agent"
        safe_name = safe_name[:64]

        raw_tools = draft.get("allowed_tools") or []
        if not isinstance(raw_tools, list):
            raw_tools = []

        accepted_tools: list[str] = []
        rejected_tools: list[str] = []
        for tool in raw_tools:
            t_name = str(tool).strip()
            if not t_name:
                continue
            if t_name in available:
                if t_name not in accepted_tools:
                    accepted_tools.append(t_name)
            else:
                rejected_tools.append(t_name)

        # Flag ONLY SENSITIVE (MEDIUM) and DESTRUCTIVE (HIGH) tools; LOW (NORMAL/READ_ONLY) are not flagged.
        flagged_tools: list[dict[str, str]] = []
        for t_name in accepted_tools:
            tier = get_action_tier(t_name)
            if tier in (RiskTier.MEDIUM, RiskTier.HIGH):
                label = "DESTRUCTIVE" if tier == RiskTier.HIGH else "SENSITIVE"
                flagged_tools.append({"tool": t_name, "tier": tier.value, "risk": label})

        raw_steps = draft.get("steps") or []
        if not isinstance(raw_steps, list):
            raw_steps = []
        draft_steps = [str(s).strip() for s in raw_steps if str(s).strip()][:12]

        spec = validate_spec_dict(
            {
                "name": safe_name,
                "description": str(draft.get("description") or clean_desc).strip(),
                "schedule": str(draft.get("schedule") or "manual").strip(),
                "goal": str(draft.get("goal") or clean_desc).strip(),
                "allowed_tools": accepted_tools,
                "connectors": list(draft.get("connectors") or []),
                "steps": draft_steps,
                "allow_cloud_fallback": bool(draft.get("allow_cloud_fallback", False)),
                "model_tier": str(draft.get("model_tier") or "fast").strip().lower(),
                "output": str(draft.get("output") or "hud_notification").strip().lower(),
                "enabled": True,
            }
        )
        return {
            "spec": spec,
            "toml": serialize_spec_toml(spec),
            "flagged_tools": flagged_tools,
            "rejected_tools": rejected_tools,
            "requires_confirmation": True,
        }
