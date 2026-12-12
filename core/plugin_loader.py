"""
Plugin discovery, validation, collision detection, and dispatch.

Discovery runs once (JarvisLive.__init__ calls discover_plugins()); the resulting
PluginRegistry is cached for the process lifetime. Enable/disable state is re-read
from config on every call to get_tool_declarations() / run() / list_for_ui(), so
toggling a plugin does not require restarting the app or re-importing anything.
"""

from __future__ import annotations

import importlib
import importlib.util
import inspect
import re
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Optional

from core.schema_utils import (
    _BEHAVIORS,
    _SCHEDULING,
    _opt_text,
    _opt_tier,
    _opt_upper,
    validate_parameters,
)
from memory.config_manager import get_plugin_config, get_plugin_enabled

_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
_DEFAULT_PARAMS = {"type": "OBJECT", "properties": {}}


class LazyPluginHandler:
    """Thread-safe lazy callable proxy for a plugin's run() function."""

    def __init__(self, plugin_name: str, module_name: str, file_name: str):
        self.plugin_name = plugin_name
        self.module_name = module_name
        self.file_name = file_name
        self._target_fn: Optional[Callable] = None
        self._load_error: Optional[str] = None
        self._lock = threading.Lock()

    def resolve(self) -> Callable:
        if self._target_fn is not None:
            return self._target_fn
        with self._lock:
            if self._target_fn is not None:
                return self._target_fn
            if self._load_error is not None:
                raise ImportError(self._load_error)
            try:
                mod = importlib.import_module(self.module_name)
                fn = getattr(mod, "run", None)
                if not callable(fn):
                    raise ImportError(f"Plugin '{self.plugin_name}' has no callable run().")
                self._target_fn = fn
                return fn
            except Exception as e:
                self._load_error = f"Failed to load plugin '{self.plugin_name}' from {self.file_name}: {e}"
                raise ImportError(self._load_error) from e

    def __call__(self, *args, **kwargs):
        fn = self.resolve()
        return fn(*args, **kwargs)

    def __repr__(self) -> str:
        return f"<LazyPluginHandler for {self.plugin_name} ({self.module_name}.run)>"


@dataclass
class PluginRecord:
    name: str
    description: str = ""
    parameters: dict = field(default_factory=lambda: dict(_DEFAULT_PARAMS))
    run: Optional[Callable] = None
    file: str = ""
    valid: bool = False
    error: str = ""
    settings: Optional[dict] = None  # optional PLUGIN_SETTINGS schema (config fields)
    behavior: Optional[str] = None  # None = the API's default (blocking)
    scheduling: Optional[str] = None  # None = the API's default (WHEN_IDLE)
    # Read by providers/schema.py when a small model gets a tool budget; never
    # sent to any API — main.py strips both before the Gemini config is built.
    #   tier   "core" | "extra" — this file's own opinion of whether it should
    #          survive a tight budget, instead of that being decided by the
    #          order files happen to be discovered in.
    #   brief  a short description used in place of the long one when a budget
    #          is in force. Nothing is deleted: Gemini still gets the full text.
    tier: Optional[str] = None
    brief: Optional[str] = None
    permissions: Optional[list] = None


class PluginRegistry:
    def __init__(
        self,
        plugins: dict[str, PluginRecord],
        logger: Callable[[str], None],
        notify: Callable[[str], None] | None = None,
    ):
        self._plugins = plugins  # name -> PluginRecord, VALID entries only
        self._all_records: list[PluginRecord] = []  # valid + invalid, for UI listing
        self._logger = logger
        # Where user-facing notices go. `logger` is the console transcript and
        # carries everything; `notify` reaches the activity log, so only things
        # the user has to know about are sent to it. Defaults to dropping them,
        # which keeps every existing single-sink caller working unchanged.
        self._notify = notify or (lambda _msg: None)

    # -- called by main.py at LiveConnectConfig build time --
    def get_tool_declarations(self) -> list[dict]:
        decls = []
        for name, rec in self._plugins.items():
            if get_plugin_enabled(name):
                decl = {
                    "name": rec.name,
                    "description": rec.description,
                    "parameters": rec.parameters,
                }
                if rec.behavior:
                    decl["behavior"] = rec.behavior
                # Budget metadata. NOT part of any API's schema — main.py calls
                # providers.schema.strip_meta() before the Gemini config is
                # built, and budget() consumes them on the local-engine path.
                if rec.tier:
                    decl["tier"] = rec.tier
                if rec.brief:
                    decl["brief"] = rec.brief
                decls.append(decl)
        return decls

    def has(self, name: str) -> bool:
        return name in self._plugins

    def scheduling(self, name: str) -> Optional[str]:
        """How this plugin's result should re-enter the conversation, if it said."""
        rec = self._plugins.get(name)
        return rec.scheduling if rec else None

    # -- called by main.py from _execute_tool's else branch --
    def run(self, name: str, parameters: dict, player=None, session_memory=None) -> str:
        rec = self._plugins.get(name)
        if rec is None or not rec.valid:
            return f"Plugin '{name}' is not available."
        if not get_plugin_enabled(name):
            return f"The '{name}' plugin is currently disabled."

        val_ok, val_err = validate_parameters(rec.parameters or {}, parameters or {})
        if not val_ok:
            return f"Invalid arguments for plugin '{name}': {val_err}"

        from core.permissions import ActionExecutionGuard

        ctx = {"player": player, "session_memory": session_memory}

        def _plugin_handler(parameters: dict, **kwargs):
            res = _call_run(rec.run, parameters, player, session_memory)
            return res if res is not None else "Done."

        act_res = ActionExecutionGuard.guard_and_execute(
            action_name=name,
            parameters=parameters or {},
            handler=_plugin_handler,
            ctx=ctx,
            logger=self._logger,
        )
        return act_res.message or act_res.to_speech_text()

    # -- called by ui.py's settings tab to render per-plugin config forms --
    def settings_schemas(self) -> list[dict]:
        """One entry per settings SECTION, for enabled plugins that declare a
        PLUGIN_SETTINGS schema. Sections are deduped by namespace so a suite of
        plugins sharing one namespace (e.g. the printer trio) shows a single
        form. Current stored values are merged in so the UI can pre-fill fields.
        """
        seen: set[str] = set()
        out: list[dict] = []
        for name, rec in self._plugins.items():
            if not rec.settings or not get_plugin_enabled(name):
                continue
            ns = rec.settings.get("namespace") or rec.name
            if ns in seen:
                continue
            seen.add(ns)
            out.append(
                {
                    "plugin": rec.name,
                    "namespace": ns,
                    "title": rec.settings.get("title") or rec.name,
                    "fields": rec.settings.get("fields", []),
                    "values": get_plugin_config(ns),
                    "action": rec.settings.get("action"),  # optional test/connect button
                }
            )
        return out

    # -- called by ui.py's Plugin Manager overlay --
    def list_for_ui(self) -> list[dict]:
        out = []
        for rec in self._all_records:
            out.append(
                {
                    "name": rec.name,
                    "description": rec.description,
                    "file": rec.file,
                    "valid": rec.valid,
                    "error": rec.error,
                    "enabled": get_plugin_enabled(rec.name) if rec.valid else False,
                }
            )
        return out


def _call_run(run_fn, parameters, player, session_memory):
    """Invoke run() passing only the kwargs it actually declares (or all of them
    if it has **kwargs), so a minimal `def run(parameters):` plugin still works."""
    sig = inspect.signature(run_fn)
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    kwargs = {}
    if has_var_kw or "player" in sig.parameters:
        kwargs["player"] = player
    if has_var_kw or "session_memory" in sig.parameters:
        kwargs["session_memory"] = session_memory
    return run_fn(parameters, **kwargs)


def _validate(module, filename: str) -> PluginRecord:
    """Returns a PluginRecord; .valid=False + .error set on any problem. Never raises."""
    plugin_meta = getattr(module, "PLUGIN", None)
    if not isinstance(plugin_meta, dict):
        return PluginRecord(name=Path(filename).stem, file=filename, error="Missing PLUGIN dict constant.")

    name = plugin_meta.get("name")
    if not isinstance(name, str) or not _NAME_RE.match(name):
        return PluginRecord(
            name=str(name or Path(filename).stem),
            file=filename,
            error="PLUGIN['name'] missing or not a valid identifier "
            "(letters/digits/underscore, must start with letter/underscore).",
        )

    description = plugin_meta.get("description")
    if not isinstance(description, str) or not description.strip():
        return PluginRecord(name=name, file=filename, error="PLUGIN['description'] missing or empty.")

    parameters = plugin_meta.get("parameters", _DEFAULT_PARAMS)
    if not isinstance(parameters, dict) or parameters.get("type") != "OBJECT":
        return PluginRecord(
            name=name, file=filename, error='PLUGIN[\'parameters\'] must be a dict with "type": "OBJECT".'
        )

    run_fn = getattr(module, "run", None)
    if not callable(run_fn):
        return PluginRecord(name=name, file=filename, error="Missing callable run(parameters, ...) function.")

    # Optional, self-describing settings schema (rendered by the settings UI).
    # A malformed schema is ignored, never fatal — the plugin still loads.
    settings = getattr(module, "PLUGIN_SETTINGS", None)
    if not (isinstance(settings, dict) and isinstance(settings.get("fields"), list)):
        settings = None

    permissions = plugin_meta.get("permissions") or getattr(module, "PERMISSIONS", None)
    if not isinstance(permissions, list):
        permissions = None

    return PluginRecord(
        name=name,
        description=description.strip(),
        parameters=parameters,
        run=run_fn,
        file=filename,
        valid=True,
        error="",
        settings=settings,
        behavior=_opt_upper(plugin_meta.get("behavior"), _BEHAVIORS),
        scheduling=_opt_upper(plugin_meta.get("scheduling"), _SCHEDULING),
        tier=_opt_tier(plugin_meta.get("tier")),
        brief=_opt_text(plugin_meta.get("brief")),
        permissions=permissions,
    )


# The app's own top-level packages. Named explicitly rather than only probed on
# disk, because the case that matters most is the folder being ABSENT: a plugin
# importing core.undo on a build with no core/ at all must still be told to
# update, not to install something called "core".
_FIRST_PARTY = {"core", "memory", "actions", "plugins", "dashboard", "config"}


def _is_first_party(top: str, plugins_dir: Path) -> bool:
    """True when `top` names part of this app rather than a third-party package.

    The disk probe is the second half so a package added to the project later is
    recognised without anyone remembering to edit the set above.
    """
    if top in _FIRST_PARTY:
        return True
    root = plugins_dir.parent
    try:
        return (root / top).is_dir() or (root / f"{top}.py").is_file()
    except OSError:
        return False


def _load_error(path: Path, plugins_dir: Path, exc: Exception) -> str:
    """Turn an import failure into something the person who downloaded the file
    can act on.

    Plugins are shared one file at a time, but some of them sit on a helper —
    anything named with a leading underscore, which this loader deliberately
    skips so it is never treated as a plugin of its own. Download the plugin
    without its helper and Python reports `No module named 'plugins._x'`, which
    is accurate and tells a non-programmer nothing. Naming the missing file, and
    saying it belongs next to this one, turns a support question into a
    thirty-second fix. Nothing here is specific to any plugin: the helper's name
    comes from the exception itself.
    """
    if isinstance(exc, ModuleNotFoundError):
        missing = (getattr(exc, "name", "") or "").split(".")
        if len(missing) == 2 and missing[0] == "plugins" and missing[1].startswith("_"):
            helper = missing[1] + ".py"
            return (
                f"Needs the shared file '{helper}', which is not in "
                f"{plugins_dir.name}/. It comes with this plugin — download "
                f"'{helper}' into the same folder as {path.name} and restart."
            )
        if missing and missing[0] not in ("plugins",):
            if _is_first_party(missing[0], plugins_dir):
                # 'pip install core' is not merely unhelpful — it is dangerous
                # advice. These names belong to this project, and telling
                # somebody to install a same-named stranger from an index is a
                # supply-chain hazard dressed up as a fix. A plugin written
                # against a newer Mark reaches this line, and the honest answer
                # is that the app is behind the plugin, not that a package is
                # absent.
                needed = "/".join(missing) + ".py"
                return (
                    f"Needs '{needed}', which is part of this app rather than "
                    f"something to install — your copy doesn't have it, so it "
                    f"comes with a newer version. Update the app; there is "
                    f"nothing to pip install."
                )
            return f"Needs a package that is not installed: pip install {missing[0]}"
    return f"Failed to load: {exc}"


def _plugin_to_manifest_entry(rec: PluginRecord) -> dict:
    return {
        "name": rec.name,
        "description": rec.description,
        "parameters": rec.parameters,
        "tier": rec.tier,
        "brief": rec.brief,
        "behavior": rec.behavior,
        "scheduling": rec.scheduling,
        "settings": rec.settings,
        "permissions": rec.permissions,
        "file": rec.file,
    }


def _plugin_from_manifest_entry(entry: dict, module_name: str, filename: str) -> PluginRecord:
    name = entry.get("name", Path(filename).stem)
    run_fn: Callable
    if module_name in sys.modules and callable(getattr(sys.modules[module_name], "run", None)):
        run_fn = getattr(sys.modules[module_name], "run")
    else:
        run_fn = LazyPluginHandler(name, module_name, filename)
    return PluginRecord(
        name=name,
        description=entry.get("description", ""),
        parameters=entry.get("parameters", _DEFAULT_PARAMS),
        run=run_fn,
        file=filename,
        valid=True,
        error="",
        settings=entry.get("settings"),
        behavior=entry.get("behavior"),
        scheduling=entry.get("scheduling"),
        tier=entry.get("tier"),
        brief=entry.get("brief"),
        permissions=entry.get("permissions"),
    )


def discover_plugins(
    plugins_dir: Path,
    core_tool_names: set[str],
    logger: Callable[[str], None] = print,
    notify: Callable[[str], None] | None = None,
    manifest_path: Path | None = None,
    verbose: bool = False,
) -> PluginRegistry:
    """
    Scans plugins_dir for *.py files (skips files starting with '_', e.g. __init__.py,
    _template.py, and any shared-helper modules an author prefixes with '_').
    Uses a persistent manifest cache so unchanged plugins are not imported at startup.
    """
    from core.tool_manifest import default_manifest_path, load_manifest, save_manifest_atomic

    t0 = time.perf_counter()
    plugins_dir.mkdir(parents=True, exist_ok=True)
    mpath = manifest_path or default_manifest_path(plugins_dir.parent)
    manifest = load_manifest(mpath)
    manifest_files: dict = manifest["files"]
    manifest_dirty = False

    valid: dict[str, PluginRecord] = {}
    all_records: list[PluginRecord] = []
    seen_rel_keys: set[str] = set()
    rescanned = 0
    imported = 0

    files = sorted(plugins_dir.glob("*.py"), key=lambda p: p.name)  # deterministic order
    for path in files:
        if path.name.startswith("_"):
            continue
        rel_key = f"plugins/{path.name}"
        seen_rel_keys.add(rel_key)
        try:
            st = path.stat()
            mtime = st.st_mtime
            size = st.st_size
            module_name = f"plugins.{path.stem}"

            cached = manifest_files.get(rel_key)
            if (
                isinstance(cached, dict)
                and cached.get("mtime") == mtime
                and cached.get("size") == size
                and isinstance(cached.get("tools"), list)
                and len(cached["tools"]) == 1
                and isinstance(cached["tools"][0], dict)
            ):
                rec = _plugin_from_manifest_entry(cached["tools"][0], module_name, path.name)
            else:
                rescanned += 1
                if module_name in sys.modules:
                    module = sys.modules[module_name]
                else:
                    imported += 1
                    spec = importlib.util.spec_from_file_location(module_name, path)
                    if spec is None or spec.loader is None:
                        raise ImportError("could not build import spec")
                    module = importlib.util.module_from_spec(spec)
                    sys.modules[module_name] = module
                    try:
                        spec.loader.exec_module(module)
                    except Exception:
                        sys.modules.pop(module_name, None)
                        raise

                rec = _validate(module, path.name)
                if rec.valid:
                    manifest_files[rel_key] = {
                        "mtime": mtime,
                        "size": size,
                        "tools": [_plugin_to_manifest_entry(rec)],
                    }
                    manifest_dirty = True

            if rec.valid and rec.name in core_tool_names:
                rec = PluginRecord(
                    name=rec.name, file=path.name, error=f"Name '{rec.name}' collides with a core tool — rejected."
                )
            elif rec.valid and rec.name in valid:
                other = valid[rec.name].file
                rec = PluginRecord(
                    name=rec.name,
                    file=path.name,
                    error=f"Name '{rec.name}' already used by plugin '{other}' — rejected.",
                )

        except Exception as e:
            rec = PluginRecord(name=path.stem, file=path.name, error=_load_error(path, plugins_dir, e))
            traceback.print_exc()

        all_records.append(rec)
        if rec.valid:
            valid[rec.name] = rec
            if verbose:
                logger(f"Plugin loaded: {rec.name} ({path.name})")
            # Auto-register plugin permissions with central PermissionRegistry
            try:
                from core.permissions import (
                    NORMAL,
                    POLICY_ALLOW,
                    POLICY_ASK,
                    READ_ONLY,
                    SENSITIVE,
                    PermissionEntry,
                    get_permission_registry,
                )

                preg = get_permission_registry()
                if rec.permissions and isinstance(rec.permissions, list):
                    for p in rec.permissions:
                        if isinstance(p, dict):
                            p_id = p.get("id") or f"plugin:{rec.name}"
                            p_label = p.get("label") or rec.name
                            p_desc = p.get("description") or rec.description
                            p_tier = str(p.get("tier") or SENSITIVE).lower()
                            p_def = POLICY_ALLOW if p_tier in (READ_ONLY, NORMAL) else POLICY_ASK
                            if "default_policy" in p:
                                p_def = str(p["default_policy"]).upper()
                            preg.register(PermissionEntry(p_id, p_label, p_desc, p_tier, p_def, rec.name))
                        elif isinstance(p, PermissionEntry):
                            preg.register(p)
                else:
                    is_ro = rec.tier == "read_only" or rec.name.endswith("_read")
                    p_tier = READ_ONLY if is_ro else SENSITIVE
                    p_pol = POLICY_ALLOW if is_ro else POLICY_ASK
                    preg.register(
                        PermissionEntry(
                            id=f"plugin:{rec.name}",
                            label=f"Plugin: {rec.name}",
                            description=rec.description or f"Extension tool {rec.name}",
                            tier=p_tier,
                            default_policy=p_pol,
                            owner=rec.name,
                        )
                    )
            except Exception as pe:
                logger(f"Failed to auto-register permissions for plugin '{rec.name}': {pe}")
        else:
            logger(f"Plugin rejected: {path.name} — {rec.error}")

    # Prune deleted plugin files from manifest
    stale_keys = [k for k in list(manifest_files.keys()) if k.startswith("plugins/") and k not in seen_rel_keys]
    for k in stale_keys:
        del manifest_files[k]
        manifest_dirty = True

    if manifest_dirty:
        save_manifest_atomic(mpath, manifest)

    elapsed_ms = int((time.perf_counter() - t0) * 1000)
    notify = notify or (lambda _msg: None)
    registry = PluginRegistry(valid, logger, notify)
    registry._all_records = all_records
    rejected = len(all_records) - len(valid)
    logger(
        f"[Plugins] {len(valid)} plugins from manifest in {elapsed_ms} ms "
        f"({rescanned} re-scanned, {imported} imported, {rejected} rejected)"
    )
    # The activity log is the user's conversation, not a boot transcript: a
    # plugin that loaded correctly is not news, so only a failure surfaces there
    # — and then as one line, because the per-plugin detail is on the console.
    if rejected:
        notify(f"{rejected} plugin(s) could not be loaded — see the console.")
    return registry
