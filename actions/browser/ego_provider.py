"""
actions/browser/ego_provider.py — Ego(lite) Browser Engine Provider.

Controls Ego Lite Chromium browser via its native Node.js automation harness (ego-browser).
Supports isolated task Spaces, semantic snapshots, durable element references (@N),
and shared authentication states without disrupting the user's active desktop windows.
"""

from __future__ import annotations

import json
import logging
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from actions.browser.base_provider import BrowserProvider
from actions.browser.browser_models import BrowserStatus, ElementRef, SpaceInfo, TabInfo
from memory import config_manager

logger = logging.getLogger("ego_provider")


def locate_ego_executable() -> Optional[str]:
    """Find ego-browser executable on the system."""
    which_path = shutil.which("ego-browser")
    if which_path:
        return str(Path(which_path).resolve())

    # Windows standard locations
    if platform.system() == "Windows":
        candidates = [
            Path(os.environ.get("LOCALAPPDATA", "")) / ".." / ".local" / "share" / "ego" / "active_version_dir" / "ego-browser.exe",
            Path.home() / ".local" / "share" / "ego" / "active_version_dir" / "ego-browser.exe",
            Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Citro Labs" / "ego lite" / "Application" / "0.6.4.22" / "ego-browser.exe",
            Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Ego" / "ego-browser.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ego" / "ego-browser.exe",
        ]
        for c in candidates:
            try:
                res = c.resolve()
                if res.is_file():
                    return str(res)
            except Exception:
                continue

    return None


def locate_ego_gui_executable() -> Optional[str]:
    """Find ego.exe (Ego Lite GUI browser application) on the system."""
    which_path = shutil.which("ego")
    if which_path:
        return str(Path(which_path).resolve())

    # Check next to ego-browser executable
    cli_exe = locate_ego_executable()
    if cli_exe:
        cli_p = Path(cli_exe)
        candidates_near = [
            cli_p.parent / "ego.exe",
            cli_p.parent.parent / "ego.exe",
            cli_p.parent.parent.parent / "ego.exe",
        ]
        for c in candidates_near:
            try:
                if c.is_file():
                    return str(c.resolve())
            except Exception:
                pass

    if platform.system() == "Windows":
        candidates = [
            Path(os.environ.get("PROGRAMFILES", "C:\\Program Files")) / "Citro Labs" / "ego lite" / "Application" / "ego.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "C:\\Program Files (x86)")) / "Citro Labs" / "ego lite" / "Application" / "ego.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "ego" / "ego.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Citro Labs" / "ego lite" / "Application" / "ego.exe",
        ]
        for c in candidates:
            try:
                if c.is_file():
                    return str(c.resolve())
            except Exception:
                continue

    return None


class EgoLiteProvider(BrowserProvider):
    """
    Ego(lite) Browser Automation Engine.
    Executes automation within isolated task Spaces with semantic DOM perception.
    """

    def __init__(
        self,
        executable_path: Optional[str] = None,
        session_id: Optional[str] = None,
        use_session: bool = True,
    ):
        self._exe = executable_path or locate_ego_executable()
        self._gui_exe: Optional[str] = locate_ego_gui_executable()
        self._is_foreground: bool = False
        self._session_id: str = (session_id or "jarvis-ego-bridge").strip()
        self._use_session: bool = bool(use_session)
        self._session_warm: bool = False
        self._active_space_id: Optional[int | str] = None
        self._active_space_name: str = "JARVIS Workspace"
        self._active_page_label: str = ""
        self._last_url: str = ""
        self._last_title: str = ""
        self._last_raw_snapshot: str = ""
        self._element_map: Dict[int, ElementRef] = {}
        self._lock = threading.Lock()
        self._last_error: Optional[str] = None
        self._health_cache: Optional[Tuple[float, bool, str]] = None
        self._warm_connected: bool = False
        self._reconnect_failures: int = 0
        self._backoff_until: float = 0.0

    @property
    def name(self) -> str:
        return "ego"

    @property
    def executable(self) -> Optional[str]:
        return self._exe

    @property
    def is_foreground(self) -> bool:
        return self._is_foreground

    @is_foreground.setter
    def is_foreground(self, val: bool) -> None:
        self._is_foreground = bool(val)

    @property
    def is_connected(self) -> bool:
        ok, _ = self.check_health(timeout=2.0)
        return ok

    @property
    def active_page_url(self) -> Optional[str]:
        return self._last_url or None

    @property
    def active_page_title(self) -> Optional[str]:
        return self._last_title or None

    @property
    def active_space_id(self) -> Optional[int | str]:
        return self._active_space_id

    # ── Script Execution Core (Warm --session Bridge) ─────────────────────────

    @staticmethod
    def _wrap_session_script(js_body: str) -> str:
        """
        Wrap a JS snippet in an isolated async IIFE for `ego-browser nodejs --session`.
        Prevents top-level const/let redeclaration errors across rounds while
        preserving `globalThis.__jarvisEgoBridge` caching and capturing `console.log`
        output into the returned expression value via a lexical `console` shadow.
        """
        return (
            "await (async () => {\n"
            "  const __logs = [];\n"
            "  const console = {\n"
            "    ...globalThis.console,\n"
            "    log: (...a) => __logs.push(a.map(x => typeof x === 'string' ? x : JSON.stringify(x)).join(' ')),\n"
            "  };\n"
            f"{js_body}\n"
            "  return __logs.join('\\n');\n"
            "})()"
        )

    def _spawn_nodejs(self, cmd: List[str], payload: str, timeout: float) -> Tuple[int, str, str]:
        """Run one ego-browser nodejs invocation with silent window flags on Windows."""
        popen_kwargs: Dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
        }
        if platform.system() == "Windows":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.Popen(cmd, **popen_kwargs)
        try:
            stdout, stderr = proc.communicate(payload, timeout=timeout)
            return proc.returncode, stdout or "", stderr or ""
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
            except Exception:
                pass
            raise

    def reset_session(self) -> None:
        """Terminate the warm Node.js bridge session cleanly (best effort)."""
        self._session_warm = False
        if not self._exe or not self._use_session:
            return
        try:
            self._spawn_nodejs(
                [self._exe, "nodejs", "--session", self._session_id, "--timeout-ms=3000"],
                "process.exit(0)",
                timeout=4.0,
            )
        except Exception:
            pass

    def _run_script(self, js_body: str, timeout: float = 25.0) -> Tuple[int, str, str]:
        """
        Execute JavaScript inside the persistent ego-browser Node.js session bridge.
        Falls back to one-shot `ego-browser nodejs` if `--session` is unsupported
        or needs recovery. Returns (exit_code, stdout, stderr).
        """
        if not self._exe:
            self._exe = locate_ego_executable()
        if not self._exe:
            err = "Ego(lite) binary (ego-browser) was not found on this machine."
            self._last_error = err
            return -1, "", err

        with self._lock:
            try:
                if self._use_session:
                    timeout_ms = int(max(1000, min(float(timeout) * 1000, 600000)))
                    cmd = [
                        self._exe,
                        "nodejs",
                        "--session",
                        self._session_id,
                        f"--timeout-ms={timeout_ms}",
                    ]
                    payload = self._wrap_session_script(js_body)
                    rc, stdout, stderr = self._spawn_nodejs(cmd, payload, timeout=timeout)

                    # Detect legacy binary without --session support or deadline reset
                    combined_low = (stdout + "\n" + stderr).lower()
                    if rc != 0 and any(
                        tok in combined_low for tok in ("unknown option", "unrecognized option", "unexpected argument")
                    ):
                        self._use_session = False
                        self._session_warm = False
                        rc, stdout, stderr = self._spawn_nodejs([self._exe, "nodejs"], js_body, timeout=timeout)
                    elif rc != 0 and "ego_deadline" in combined_low:
                        self._session_warm = False
                else:
                    rc, stdout, stderr = self._spawn_nodejs([self._exe, "nodejs"], js_body, timeout=timeout)

                if rc != 0:
                    safe_err = config_manager.redact_secret(stderr.strip() or f"Process exited with code {rc}")
                    self._last_error = safe_err
                    self._warm_connected = False
                    self._session_warm = False
                    self._health_cache = None
                else:
                    self._warm_connected = True
                    self._session_warm = self._use_session
                    self._reconnect_failures = 0
                return rc, stdout, stderr
            except subprocess.TimeoutExpired:
                err = f"Ego(lite) command timed out after {timeout:.1f}s."
                self._last_error = err
                self._warm_connected = False
                self._session_warm = False
                self._health_cache = None
                return -1, "", err
            except Exception as e:
                err = config_manager.redact_secret(f"Failed to execute ego-browser: {e}")
                self._last_error = err
                self._warm_connected = False
                self._session_warm = False
                self._health_cache = None
                return -1, "", err

    def _build_space_preamble(self, page_label: Optional[str] = None) -> str:
        """Construct JavaScript preamble using the warm bridge space cache when available."""
        space_repr = json.dumps(self._active_space_id) if self._active_space_id is not None else "null"
        name_repr = json.dumps(self._active_space_name)
        label_repr = json.dumps(page_label if page_label is not None else self._active_page_label)
        return f"""
const TARGET_SPACE_ID = {space_repr};
const TARGET_SPACE_NAME = {name_repr};
const TARGET_PAGE_LABEL = {label_repr};
const __bridge = (globalThis.__jarvisEgoBridge = globalThis.__jarvisEgoBridge || {{ tasks: new Map() }});
let task = null;
let allTabs = null;

async function _bindSpace(entry) {{
    if (!entry) return null;
    if (entry.ownership === "user") {{
        return await claimTaskSpace(entry.id);
    }}
    if (entry.ownership === "agentDelegatedToUser") {{
        return await takeOverTaskSpace(entry.id);
    }}
    return await useTaskSpace(entry.id);
}}

const __cacheKey = TARGET_SPACE_ID !== null ? `id:${{TARGET_SPACE_ID}}` : `name:${{TARGET_SPACE_NAME}}`;
const __cachedTask = __bridge.tasks.get(__cacheKey);
if (__cachedTask) {{
    try {{
        allTabs = await __cachedTask.tabs();
        task = __cachedTask;
    }} catch (_) {{
        __bridge.tasks.delete(__cacheKey);
        task = null;
        allTabs = null;
    }}
}}

if (!task) {{
    const allSpaces = await listTaskSpaces();
    if (TARGET_SPACE_ID !== null) {{
        const existing = allSpaces.find(s => s.id === TARGET_SPACE_ID);
        if (existing) {{
            task = await _bindSpace(existing);
        }}
    }}
    if (!task) {{
        const byName = allSpaces.find(s => s.ownership === "agent" && s.name === TARGET_SPACE_NAME)
            || allSpaces.find(s => s.name === TARGET_SPACE_NAME);
        if (byName) {{
            task = await _bindSpace(byName);
        }} else {{
            task = await createTaskSpace(TARGET_SPACE_NAME);
        }}
    }}
    __bridge.tasks.set(`id:${{task.spaceId}}`, task);
    __bridge.tasks.set(`name:${{TARGET_SPACE_NAME}}`, task);
    allTabs = await task.tabs();
}}

const activeSpaceId = task.spaceId;
let targetTab = null;
if (TARGET_PAGE_LABEL) {{
    targetTab = allTabs.find(t => t.label === TARGET_PAGE_LABEL);
}}
if (!targetTab) {{
    targetTab = allTabs.find(t => t.active && t.label) || allTabs.find(t => t.label) || allTabs[0];
}}
let page = targetTab
    ? (targetTab.page || (targetTab.label ? task.page(targetTab.label) : null))
    : null;
if (!page) {{
    const pages = await task.pages();
    page = pages[0] ?? await task.newPage();
}}
const activePageLabel = page.label || (targetTab && targetTab.label) || "p1";
"""

    # ── Health & Status ───────────────────────────────────────────────────────

    def invalidate_health_cache(self) -> None:
        """Invalidate cached health status (e.g. after a connection drop)."""
        self._health_cache = None
        self._warm_connected = False

    def check_health(self, timeout: float = 2.0, force: bool = False) -> Tuple[bool, str]:
        if not self._exe:
            self._exe = locate_ego_executable()
        if not self._exe or not Path(self._exe).is_file():
            return False, f"Ego(lite) executable (ego-browser) was not found at '{self._exe or 'PATH'}'."

        now = time.monotonic()
        if not force and self._health_cache is not None:
            cached_ts, cached_ok, cached_msg = self._health_cache
            ttl = config_manager.get_ego_space_config().get("ego_health_ttl_seconds", 15.0)
            if (now - cached_ts) < ttl:
                return cached_ok, cached_msg

        if not force and now < self._backoff_until:
            return False, self._last_error or "Ego(lite) is in reconnect backoff."

        script = """
try {
    const spaces = await listTaskSpaces();
    console.log(JSON.stringify({ ok: true, spaceCount: spaces.length }));
} catch (e) {
    console.log(JSON.stringify({ ok: false, error: String(e) }));
}
"""
        code, out, err = self._run_script(script, timeout=timeout)
        combined = (out + "\n" + err).strip()
        if code == 0 and '"ok":true' in combined:
            msg = "Ego(lite) browser is running and responsive."
            self._health_cache = (time.monotonic(), True, msg)
            self._warm_connected = True
            self._reconnect_failures = 0
            self._backoff_until = 0.0
            return True, msg

        self._reconnect_failures += 1
        backoff = min(10.0, 0.5 * (2 ** min(self._reconnect_failures - 1, 4)))
        self._backoff_until = time.monotonic() + backoff
        self._warm_connected = False
        fail_msg = config_manager.redact_secret(f"Ego(lite) health check failed: {err.strip() or combined}")
        self._health_cache = (time.monotonic(), False, fail_msg)
        return False, fail_msg

    def get_status(self) -> BrowserStatus:
        name_repr = json.dumps(self._active_space_name)
        space_repr = json.dumps(self._active_space_id) if self._active_space_id is not None else "null"
        script = f"""
try {{
    const spaces = await listTaskSpaces();
    let currentTabs = [];
    let curTitle = "";
    let curUrl = "";
    let curSpaceId = null;

    if (spaces.length > 0) {{
        const targetId = {space_repr};
        const targetName = {name_repr};
        const agentS = (targetId !== null && spaces.find(s => s.id === targetId))
            || spaces.find(s => s.name === targetName)
            || spaces.find(s => s.ownership === "agent")
            || spaces[0];
        curSpaceId = agentS.id;
        try {{
            const t = agentS.ownership === "user"
                ? await claimTaskSpace(agentS.id)
                : agentS.ownership === "agentDelegatedToUser"
                    ? await takeOverTaskSpace(agentS.id)
                    : await useTaskSpace(agentS.id);
            const tb = await t.tabs();
            currentTabs = tb.map((tab, idx) => ({{
                index: idx,
                label: tab.label || "",
                title: tab.title || "Tab",
                url: tab.url || "",
                targetId: tab.targetId || "",
                isActive: Boolean(tab.active)
            }}));
            const activeTab = tb.find(tab => tab.active && tab.label) || tb.find(tab => tab.label) || tb[0];
            const p = activeTab ? (activeTab.page || t.page(activeTab.label)) : (await t.pages())[0];
            if (p) {{
                curTitle = await p.title();
                curUrl = await p.url();
            }}
        }} catch (_) {{}}
    }}

    console.log(JSON.stringify({{
        ok: true,
        spaces,
        activeSpaceId: curSpaceId,
        activeTitle: curTitle,
        activeUrl: curUrl,
        tabs: currentTabs
    }}));
}} catch (err) {{
    console.log(JSON.stringify({{ ok: false, error: String(err) }}));
}}
"""
        code, out, err = self._run_script(script, timeout=6.0)
        combined = (out + "\n" + err).strip()

        space_objs: List[SpaceInfo] = []
        tab_objs: List[TabInfo] = []
        is_conn = False
        cur_space = self._active_space_id
        cur_title = self._last_title
        cur_url = self._last_url

        try:
            for line in combined.splitlines():
                line = line.strip()
                if line.startswith("{") and line.endswith("}"):
                    data = json.loads(line)
                    if data.get("ok"):
                        is_conn = True
                        cur_space = data.get("activeSpaceId")
                        cur_title = data.get("activeTitle") or cur_title
                        cur_url = data.get("activeUrl") or cur_url
                        for sp in data.get("spaces", []):
                            space_objs.append(
                                SpaceInfo(
                                    id=sp.get("id"),
                                    name=sp.get("name") or f"Space {sp.get('id')}",
                                    ownership=sp.get("ownership", "user"),
                                    profile_id=sp.get("profileId", ""),
                                    profile_name=sp.get("profileName", ""),
                                    is_active=(sp.get("id") == cur_space),
                                    recent_titles=sp.get("recentTabTitles", []),
                                )
                            )
                        for tb in data.get("tabs", []):
                            tab_objs.append(
                                TabInfo(
                                    index=tb.get("index", 0),
                                    title=tb.get("title", ""),
                                    url=tb.get("url", ""),
                                    target_id=tb.get("targetId", ""),
                                    is_active=tb.get("isActive", False),
                                )
                            )
                        break
        except Exception as e:
            logger.debug(f"Error parsing status JSON: {e}")

        return BrowserStatus(
            provider="ego",
            is_connected=is_conn,
            version="ego-lite v2.2.1",
            active_space=cur_space,
            active_title=cur_title,
            active_url=cur_url,
            tab_count=len(tab_objs),
            tabs=tab_objs,
            health="healthy" if is_conn else "disconnected",
            last_error=self._last_error,
            spaces=space_objs,
        )

    # ── Observation & Semantic Snapshot ───────────────────────────────────────

    def _parse_snapshot(self, raw_snap: str) -> List[ElementRef]:
        """
        Parse Ego Lite snapshot text into indexed ElementRef items.
        Handles both Ego v2.3+ trees:
          anchor "LeetCode" [ref=1, url=https://leetcode.com/]
          button [ref=5, loc=role:button[name="Interview"]]
            text "Interview"
        and legacy single-line formats:
          anchor [ref=1, loc=href:https://example.com] text "Click Here"
        """
        elements: List[ElementRef] = []
        if not raw_snap:
            return elements

        lines = raw_snap.splitlines()
        head_re = re.compile(
            r'^(\s*)([a-zA-Z0-9_\-]+)(?:\s+"([^"]*)")?\s+\[ref=(\d+)(.*)$'
        )
        child_text_re = re.compile(r'^(\s*)text\s+"([^"]+)"\s*$')
        trailing_text_re = re.compile(r'\btext\s+"([^"]*)"')
        loc_name_re = re.compile(r'loc=role:[^,\[\]]+\[name\*?="([^"]*)"\]')

        i = 0
        while i < len(lines):
            line = lines[i]
            m = head_re.match(line)
            if not m:
                i += 1
                continue

            indent = len(m.group(1))
            role_tag = m.group(2).strip()
            inline_label = (m.group(3) or "").strip()
            ref_id = int(m.group(4))
            rest = m.group(5)

            # Balanced bracket scan for the closing ']' of [ref=...]
            depth = 1
            close_pos = -1
            for pos, ch in enumerate(rest):
                if ch == "[":
                    depth += 1
                elif ch == "]":
                    depth -= 1
                    if depth == 0:
                        close_pos = pos
                        break

            if close_pos >= 0:
                meta_str = rest[:close_pos].lstrip(", ").strip()
                trailing = rest[close_pos + 1 :]
            else:
                meta_str = rest.lstrip(", ").strip()
                trailing = ""

            trailing_text = ""
            tm = trailing_text_re.search(trailing)
            if tm:
                trailing_text = tm.group(1).strip()

            placeholder = ""
            aria_label = ""
            name_val = ""
            val = ""
            loc_val = ""

            # Extract loc=... preserving nested brackets
            loc_match = re.search(r'(?:^|,\s*)(loc=(?:role:[^,\[\]]+(?:\[[^\]]*\])?|[^,]+))', meta_str)
            if loc_match:
                loc_val = loc_match.group(1).strip()

            ln_m = loc_name_re.search(meta_str)
            loc_name = ln_m.group(1).strip() if ln_m else ""

            for key, attr in (
                ("placeholder", "placeholder"),
                ("aria-label", "aria_label"),
                ("name", "name_val"),
                ("value", "val"),
            ):
                kv_m = re.search(rf'(?:^|,\s*){key}=(?:"([^"]*)"|\'([^\']*)\'|([^,]+))', meta_str)
                if kv_m:
                    extracted = (kv_m.group(1) or kv_m.group(2) or kv_m.group(3) or "").strip()
                    if attr == "placeholder":
                        placeholder = extracted
                    elif attr == "aria_label":
                        aria_label = extracted
                    elif attr == "name_val":
                        name_val = extracted
                    elif attr == "val":
                        val = extracted

            # Collect indented child text "..." lines if no inline/trailing text was on this line
            child_texts: List[str] = []
            if not inline_label and not trailing_text:
                j = i + 1
                while j < len(lines):
                    nxt = lines[j]
                    if not nxt.strip():
                        j += 1
                        continue
                    nxt_indent = len(nxt) - len(nxt.lstrip(" "))
                    if nxt_indent <= indent:
                        break
                    if head_re.match(nxt):
                        break
                    cm = child_text_re.match(nxt)
                    if cm:
                        child_texts.append(cm.group(2).strip())
                        if len(child_texts) >= 2:
                            break
                    j += 1

            text_val = trailing_text or inline_label or " ".join(child_texts) or loc_name
            if not aria_label and loc_name:
                aria_label = loc_name

            elem = ElementRef(
                index=ref_id,
                role=role_tag,
                tag=role_tag,
                text=text_val,
                name=name_val,
                aria_label=aria_label,
                placeholder=placeholder,
                value=val,
                loc=loc_val,
                raw_ref=f"@{ref_id}",
            )
            elements.append(elem)
            i += 1

        return elements

    def _format_observation(self, data: Dict[str, Any]) -> str:
        """Update cached Ego page state from a parsed JSON observation payload and format prompt text."""
        if data.get("spaceId") is not None:
            self._active_space_id = data.get("spaceId")
        if data.get("pageLabel"):
            self._active_page_label = data.get("pageLabel")
        if data.get("title") is not None:
            self._last_title = data.get("title", "")
        if data.get("url") is not None:
            self._last_url = data.get("url", "")
        raw_snap = data.get("snap", "")
        self._last_raw_snapshot = raw_snap

        elements = self._parse_snapshot(raw_snap)
        self._element_map = {e.index: e for e in elements}

        lines = [e.to_prompt_line() for e in elements]
        elements_block = "\n".join(lines) if lines else "(No interactive elements identified in viewport)"
        snap_preview = raw_snap if len(raw_snap) <= 6000 else (raw_snap[:6000] + "\n... (snapshot truncated)")

        return (
            f"Page: '{self._last_title}' ({self._last_url}) [Tab {self._active_page_label}]\n"
            f"Interactive Elements (Ego Space #{self._active_space_id}):\n"
            f"{elements_block}\n\n"
            f"Semantic Page Structure:\n{snap_preview}"
        )

    def observe(self, enable_som: bool = False) -> str:
        script = f"""
{self._build_space_preamble()}
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
const title = await page.title();
const url = await page.url();

console.log("===EGO_OBS_START===");
console.log(JSON.stringify({{
    spaceId: activeSpaceId,
    pageLabel: activePageLabel,
    title,
    url,
    snap
}}));
console.log("===EGO_OBS_END===");
"""
        code, out, err = self._run_script(script, timeout=12.0)
        combined = out + "\n" + err

        if "===EGO_OBS_START===" in combined and "===EGO_OBS_END===" in combined:
            start = combined.find("===EGO_OBS_START===") + len("===EGO_OBS_START===")
            end = combined.find("===EGO_OBS_END===")
            block = combined[start:end].strip()
            try:
                data = json.loads(block)
                return self._format_observation(data)
            except Exception as e:
                logger.debug(f"Error parsing observation JSON: {e}")

        if code != 0:
            return f"[Ego Error] Observation failed: {err.strip() or 'Unknown error'}"
        return f"Observation completed:\n{combined.strip()}"

    # ── Navigation & Interactions ─────────────────────────────────────────────

    def navigate(self, url: str) -> str:
        url_clean = url.strip()
        if not url_clean.startswith(("http://", "https://", "about:", "file://")):
            url_clean = f"https://{url_clean}"

        url_repr = json.dumps(url_clean)
        script = f"""
{self._build_space_preamble()}
await page.goto({url_repr}, {{ waitUntil: "domcontentloaded", timeout: 15000 }});
const title = await page.title();
const curUrl = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===NAV_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url: curUrl, snap }}));
"""
        code, out, err = self._run_script(script, timeout=22.0)
        combined = out + "\n" + err

        if "===NAV_RESULT===" in combined:
            try:
                line = combined.split("===NAV_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                obs = self._format_observation(data) if data.get("snap") else ""
                if not data.get("snap"):
                    self._active_space_id = data.get("spaceId") or self._active_space_id
                    self._active_page_label = data.get("pageLabel") or self._active_page_label
                    self._last_title = data.get("title", "")
                    self._last_url = data.get("url", "")
                base_msg = f"Navigated to '{self._last_url}' (Title: '{self._last_title}') [Ego Space #{self._active_space_id}]."
                return f"{base_msg}\n{obs}" if obs else base_msg
            except Exception:
                pass

        if code == 0:
            self._last_url = url_clean
            return f"Navigated to '{url_clean}' in Ego Space #{self._active_space_id or 'main'}."
        return f"[Ego Error] Navigation failed: {err.strip() or combined.strip()}"

    def click(
        self,
        index: Optional[int] = None,
        text: Optional[str] = None,
        selector: Optional[str] = None,
    ) -> str:
        target = ""
        fallback_loc = ""
        action_label = "click element"
        if index is not None:
            target = f"@{index}"
            elem = self._element_map.get(index)
            if elem:
                fallback_loc = elem.loc or ""
                lbl = (elem.text or elem.aria_label or elem.name or "").strip()
                if lbl:
                    action_label = f"click {lbl[:30]}"
        elif text:
            clean_text = text.strip().lower()
            matched_ref = None
            for idx, elem in self._element_map.items():
                haystack = " ".join([elem.text, elem.aria_label, elem.name, elem.placeholder]).lower()
                if clean_text in (elem.text.lower(), elem.aria_label.lower(), elem.name.lower()) or (
                    clean_text and clean_text in haystack
                ):
                    matched_ref = idx
                    fallback_loc = elem.loc or ""
                    break
            if matched_ref is not None:
                target = f"@{matched_ref}"
            else:
                target = f"text={text.strip()}"
            action_label = f"click {text.strip()[:30]}"
        elif selector:
            target = selector.strip()
        else:
            return "[Error] Provide 'index' or 'text' for click action."

        target_repr = json.dumps(target)
        fallback_repr = json.dumps(fallback_loc)
        label_repr = json.dumps(action_label)
        script = f"""
{self._build_space_preamble()}
let receipt = null;
try {{
    receipt = await page.click({target_repr}, {{ timeout: 6000, label: {label_repr} }});
}} catch (primaryErr) {{
    const fb = {fallback_repr};
    if (fb) {{
        receipt = await page.click(fb, {{ timeout: 6000, label: {label_repr} }});
    }} else {{
        throw primaryErr;
    }}
}}
let targetPage = page;
let outLabel = activePageLabel;
if (receipt && Array.isArray(receipt.popups) && receipt.popups.length > 0 && receipt.popups[0].label) {{
    outLabel = receipt.popups[0].label;
    targetPage = task.page(outLabel);
    await targetPage.waitForLoadState("domcontentloaded", {{ timeout: 5000 }}).catch(() => {{}});
}} else {{
    await targetPage.waitForLoadState("domcontentloaded", {{ timeout: 2500 }}).catch(() => {{}});
    await targetPage.waitForTimeout(300);
}}
const title = await targetPage.title();
const url = await targetPage.url();
const snap = await targetPage.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===CLICK_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: outLabel, title, url, snap, dialog: receipt?.dialog || null }}));
"""
        code, out, err = self._run_script(script, timeout=18.0)
        combined = out + "\n" + err

        if "===CLICK_RESULT===" in combined:
            try:
                line = combined.split("===CLICK_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                if data.get("snap"):
                    obs = self._format_observation(data)
                else:
                    if data.get("title") is not None:
                        self._last_title = data.get("title", "")
                    if data.get("url") is not None:
                        self._last_url = data.get("url", "")
                    obs = self.observe()
                dialog_note = f" (Dialog: {data['dialog']})" if data.get("dialog") else ""
                return f"Clicked {target}.{dialog_note}\n{obs}"
            except Exception:
                pass

        if code == 0:
            obs = self.observe()
            return f"Clicked {target}.\n{obs}"
        return f"[Ego Error] Click on {target} failed: {err.strip() or combined.strip()}"

    def type_text(
        self,
        text: str,
        index: Optional[int] = None,
        selector: Optional[str] = None,
        press_enter: bool = False,
    ) -> str:
        from actions._text_utils import is_code_or_multiline, normalize_code_text

        use_paste = is_code_or_multiline(text)
        clean_text = normalize_code_text(text) if ("\n" in text or "\r" in text or "```" in text) else text

        target = ""
        fallback_loc = ""
        if index is not None:
            target = f"@{index}"
            elem = self._element_map.get(index)
            if elem:
                fallback_loc = elem.loc or ""
        elif selector:
            clean_sel = selector.strip()
            matched_ref = None
            for idx, elem in self._element_map.items():
                haystack = " ".join([elem.text, elem.aria_label, elem.name, elem.placeholder]).lower()
                if clean_sel.lower() in haystack:
                    matched_ref = idx
                    fallback_loc = elem.loc or ""
                    break
            target = f"@{matched_ref}" if matched_ref is not None else clean_sel
        else:
            target = ":focus"

        target_repr = json.dumps(target)
        fallback_repr = json.dumps(fallback_loc)
        text_repr = json.dumps(clean_text)
        press_repr = "true" if press_enter else "false"
        paste_mode = "true" if use_paste else "false"

        script = f"""
{self._build_space_preamble()}
let usedTarget = {target_repr};
if ({paste_mode}) {{
    if (usedTarget === ":focus") {{
        const editorSelectors = [
            "css=.monaco-editor .view-lines",
            "css=.monaco-editor textarea.inputarea",
            "css=.cm-content",
            "css=.CodeMirror-code",
            "css=.ace_editor .ace_content",
            "css=[contenteditable='true']",
            "css=textarea",
        ];
        for (const edSel of editorSelectors) {{
            try {{
                await page.click(edSel, {{ timeout: 1500, label: "focus code editor" }});
                break;
            }} catch (_) {{}}
        }}
        await page.waitForTimeout(80);
    }} else {{
        try {{
            await page.click(usedTarget, {{ timeout: 6000, label: "focus editor" }});
        }} catch (primaryErr) {{
            const fb = {fallback_repr};
            if (fb) {{
                usedTarget = fb;
                await page.click(usedTarget, {{ timeout: 6000, label: "focus editor" }});
            }} else {{
                throw primaryErr;
            }}
        }}
        await page.waitForTimeout(60);
    }}
    await page.keyboard.press("ControlOrMeta+a");
    await page.waitForTimeout(40);
    await page.keyboard.press("Backspace");
    await page.waitForTimeout(40);
    await page.keyboard.paste({text_repr});
}} else {{
    try {{
        await page.fill(usedTarget, {text_repr}, {{ clearFirst: true, timeout: 6000 }});
    }} catch (primaryErr) {{
        const fb = {fallback_repr};
        if (fb) {{
            usedTarget = fb;
            await page.fill(usedTarget, {text_repr}, {{ clearFirst: true, timeout: 6000 }});
        }} else {{
            throw primaryErr;
        }}
    }}
}}
if ({press_repr}) {{
    if ({paste_mode}) {{
        await page.keyboard.press("Enter");
    }} else {{
        await page.press(usedTarget, "Enter");
    }}
    await page.waitForLoadState("domcontentloaded", {{ timeout: 3500 }}).catch(() => {{}});
}}
await page.waitForTimeout(350);
const title = await page.title();
const url = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===TYPE_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, snap }}));
"""
        code, out, err = self._run_script(script, timeout=18.0)
        combined = out + "\n" + err

        if "===TYPE_RESULT===" in combined:
            try:
                line = combined.split("===TYPE_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                if data.get("snap"):
                    obs = self._format_observation(data)
                else:
                    if data.get("title") is not None:
                        self._last_title = data.get("title", "")
                    if data.get("url") is not None:
                        self._last_url = data.get("url", "")
                    obs = self.observe()
                return f"Typed '{text}' into {target}" + (" with Enter.\n" if press_enter else ".\n") + obs
            except Exception:
                pass

        if code == 0:
            obs = self.observe()
            return f"Typed '{text}' into {target}.\n{obs}"
        return f"[Ego Error] Typing into {target} failed: {err.strip() or combined.strip()}"

    def press_key(self, key: str) -> str:
        key_clean = key.strip()
        key_repr = json.dumps(key_clean)
        script = f"""
{self._build_space_preamble()}
await page.keyboard.press({key_repr});
await page.waitForTimeout(300);
console.log("KEY_PRESSED");
"""
        code, out, err = self._run_script(script, timeout=8.0)
        if code == 0 or "KEY_PRESSED" in (out + err):
            return f"Pressed key '{key_clean}' in Ego Space #{self._active_space_id}."
        return f"[Ego Error] Pressing key '{key_clean}' failed: {err.strip() or out.strip()}"

    def scroll(
        self,
        direction: str = "down",
        amount: int = 500,
        index: Optional[int] = None,
    ) -> str:
        delta = -amount if direction.lower() == "up" else amount
        target_repr = json.dumps(f"@{index}") if index is not None else "null"
        script = f"""
{self._build_space_preamble()}
const targetRef = {target_repr};
if (targetRef) {{
    await page.hover(targetRef, {{ timeout: 3000 }}).catch(() => {{}});
}} else {{
    const info = await page.info().catch(() => null);
    const vx = Math.floor((info?.viewport?.width || 1200) / 2);
    const vy = Math.floor((info?.viewport?.height || 800) / 2);
    await page.mouse.move(vx, vy);
}}
await page.mouse.wheel(0, {delta}, {{ label: "scroll {direction.lower()}" }});
await page.waitForTimeout(300);
const title = await page.title();
const url = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===SCROLL_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, snap }}));
"""
        code, out, err = self._run_script(script, timeout=12.0)
        combined = out + "\n" + err
        if "===SCROLL_RESULT===" in combined:
            try:
                line = combined.split("===SCROLL_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                obs = self._format_observation(data)
                return f"Scrolled {direction} by {amount}px.\n{obs}"
            except Exception:
                pass
        if code == 0 or "SCROLL_RESULT" in combined:
            return f"Scrolled page {direction} by {amount}px [Ego Space #{self._active_space_id}]."
        return f"[Ego Error] Scroll failed: {err.strip() or out.strip()}"

    def screenshot(self, path: str = "browser_screenshot.png") -> str:
        abs_path = str(Path(path).expanduser().resolve()).replace("\\", "/")
        path_repr = json.dumps(abs_path)
        script = f"""
{self._build_space_preamble()}
await page.screenshot({{ path: {path_repr} }});
console.log("SCREENSHOT_OK");
"""
        code, out, err = self._run_script(script, timeout=12.0)
        if code == 0 or "SCREENSHOT_OK" in (out + err):
            return f"Saved screenshot to {abs_path}."
        return f"[Ego Error] Screenshot failed: {err.strip() or out.strip()}"

    def new_tab(self, url: str = "https://google.com", index: Optional[int] = None) -> TabInfo | str:
        url_clean = url.strip() if url else ""
        if not url_clean and index is not None:
            elem = self._element_map.get(index)
            target_ref = json.dumps(f"@{index}")
            fallback_loc = json.dumps(elem.loc if elem else "")
            script = f"""
{self._build_space_preamble()}
const popupPromise = page.waitForEvent("popup", {{ timeout: 5000 }}).catch(() => null);
try {{
    await page.click({target_ref}, {{ button: "middle", timeout: 5000, label: "open link in new tab" }});
}} catch (e) {{
    const fb = {fallback_loc};
    if (fb) {{
        await page.click(fb, {{ button: "middle", timeout: 5000, label: "open link in new tab" }});
    }} else {{
        throw e;
    }}
}}
const popupPage = await popupPromise;
if (popupPage) {{
    await popupPage.waitForLoadState("domcontentloaded", {{ timeout: 8000 }}).catch(() => {{}});
    await task.cdp("Target.activateTarget", {{ targetId: popupPage.targetId }}).catch(() => {{}});
}}
const tabs = await task.tabs();
const activeTab = popupPage ? tabs.find(t => t.label === popupPage.label) : tabs.find(t => t.active);
const p = popupPage || page;
const title = await p.title();
const curUrl = await p.url();
console.log("===NEW_TAB_RESULT===");
console.log(JSON.stringify({{
    index: Math.max(0, tabs.findIndex(t => t.label === p.label)),
    label: p.label || "",
    targetId: p.targetId || "",
    title,
    url: curUrl,
    spaceId: activeSpaceId
}}));
"""
        else:
            if not url_clean:
                url_clean = "https://google.com"
            elif not url_clean.startswith(("http://", "https://", "about:", "file://")):
                url_clean = f"https://{url_clean}"
            url_repr = json.dumps(url_clean)
            script = f"""
{self._build_space_preamble()}
const newPage = await task.newPage();
if ({url_repr}) {{
    await newPage.goto({url_repr}, {{ waitUntil: "domcontentloaded", timeout: 15000 }});
}}
await task.cdp("Target.activateTarget", {{ targetId: newPage.targetId }}).catch(() => {{}});
const tabs = await task.tabs();
const title = await newPage.title();
const curUrl = await newPage.url();
const idx = tabs.findIndex(t => t.label === newPage.label);
console.log("===NEW_TAB_RESULT===");
console.log(JSON.stringify({{
    index: idx >= 0 ? idx : tabs.length - 1,
    label: newPage.label || "",
    targetId: newPage.targetId || "",
    title,
    url: curUrl,
    spaceId: activeSpaceId
}}));
"""
        code, out, err = self._run_script(script, timeout=22.0)
        combined = out + "\n" + err

        if "===NEW_TAB_RESULT===" in combined:
            try:
                line = combined.split("===NEW_TAB_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                if data.get("spaceId") is not None:
                    self._active_space_id = data.get("spaceId")
                if data.get("label"):
                    self._active_page_label = data.get("label")
                self._last_title = data.get("title", "New Tab")
                self._last_url = data.get("url", url_clean)
                self._element_map = {}
                return TabInfo(
                    index=data.get("index", 0),
                    title=self._last_title,
                    url=self._last_url,
                    target_id=data.get("targetId", ""),
                    is_active=True,
                )
            except Exception:
                pass

        if code == 0:
            self._element_map = {}
            return TabInfo(index=0, title="New Tab", url=url_clean or "", is_active=True)
        return f"[Ego Error] New tab creation failed: {err.strip() or combined.strip()}"

    def switch_tab(self, tab_index: int) -> str:
        script = f"""
{self._build_space_preamble()}
const allTabsNow = await task.tabs();
const targetIdx = {int(tab_index)};
if (targetIdx >= 0 && targetIdx < allTabsNow.length) {{
    const chosen = allTabsNow[targetIdx];
    if (chosen.targetId) {{
        await task.cdp("Target.activateTarget", {{ targetId: chosen.targetId }}).catch(() => {{}});
    }}
    const p = chosen.page || (chosen.label ? task.page(chosen.label) : null);
    const title = p ? await p.title().catch(() => chosen.title || "") : (chosen.title || "");
    const url = p ? await p.url().catch(() => chosen.url || "") : (chosen.url || "");
    console.log(JSON.stringify({{
        ok: true,
        spaceId: activeSpaceId,
        label: chosen.label || "",
        targetId: chosen.targetId || "",
        title,
        url
    }}));
}} else {{
    console.log(JSON.stringify({{ ok: false, error: "Tab index out of range" }}));
}}
"""
        code, out, err = self._run_script(script, timeout=8.0)
        combined = (out + "\n" + err).strip()
        for line in combined.splitlines():
            if line.startswith("{") and line.endswith("}"):
                try:
                    data = json.loads(line)
                    if data.get("ok"):
                        if data.get("spaceId") is not None:
                            self._active_space_id = data.get("spaceId")
                        if data.get("label"):
                            self._active_page_label = data.get("label")
                        self._last_title = data.get("title", "")
                        self._last_url = data.get("url", "")
                        self._element_map = {}
                        return (
                            f"Switched to tab [{tab_index}] '{self._last_title}' ({self._last_url}) "
                            f"in Ego Space #{self._active_space_id}."
                        )
                    return f"[Error] {data.get('error')}"
                except Exception:
                    pass
        return f"Switched tab to index {tab_index} in Ego Space #{self._active_space_id}."

    def close_tab(self, tab_index: Optional[int] = None, target_id: Optional[str] = None) -> str:
        idx_js = json.dumps(tab_index) if tab_index is not None else "null"
        tid_js = json.dumps(target_id) if target_id else "null"
        script = f"""
{self._build_space_preamble()}
const targetIdx = {idx_js};
const targetTid = {tid_js};
let closed = false;
if (targetIdx !== null || targetTid !== null) {{
    const allTabs = await task.tabs();
    let match = null;
    if (targetTid !== null) {{
        match = allTabs.find(t => t.targetId === targetTid);
    }}
    if (!match && targetIdx !== null && targetIdx >= 0 && targetIdx < allTabs.length) {{
        match = allTabs[targetIdx];
    }}
    if (match) {{
        const p = task.page(match.label || "p1");
        if (p && typeof p.close === "function") {{
            await p.close();
            closed = true;
        }}
    }}
}}
if (!closed && targetIdx === null && targetTid === null) {{
    await page.close();
    closed = true;
}}
console.log(closed ? "CLOSED_PAGE" : "PAGE_NOT_FOUND");
"""
        code, out, err = self._run_script(script, timeout=8.0)
        if code == 0 or "CLOSED_PAGE" in (out + err):
            return f"Closed tab in Ego Space #{self._active_space_id}."
        return f"[Ego Error] Closing tab failed: {config_manager.redact_secret(err.strip() or out.strip())}"

    def list_tabs(self) -> List[TabInfo]:
        script = f"""
{self._build_space_preamble()}
const tb = await task.tabs();
console.log("===TABS_LIST===");
console.log(JSON.stringify(tb.map((t, idx) => ({{
    index: idx,
    label: t.label || "",
    title: t.title || "Tab",
    url: t.url || "",
    targetId: t.targetId || "",
    isActive: Boolean(t.active)
}}))));
"""
        code, out, err = self._run_script(script, timeout=8.0)
        combined = out + "\n" + err
        tabs: List[TabInfo] = []

        if "===TABS_LIST===" in combined:
            try:
                line = combined.split("===TABS_LIST===")[1].strip().splitlines()[0]
                raw_list = json.loads(line)
                for t in raw_list:
                    tabs.append(
                        TabInfo(
                            index=t.get("index", 0),
                            title=t.get("title", ""),
                            url=t.get("url", ""),
                            target_id=t.get("targetId", ""),
                            is_active=bool(t.get("isActive", False)),
                        )
                    )
                return tabs
            except Exception:
                pass
        return tabs

    def go_back(self) -> str:
        script = f"""
{self._build_space_preamble()}
await page.evaluate("window.history.back()");
await page.waitForLoadState("domcontentloaded", {{ timeout: 4000 }}).catch(() => {{}});
await page.waitForTimeout(350);
const title = await page.title();
const url = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===BACK_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, snap }}));
"""
        code, out, err = self._run_script(script, timeout=12.0)
        combined = out + "\n" + err
        if "===BACK_RESULT===" in combined:
            try:
                line = combined.split("===BACK_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                obs = self._format_observation(data)
                return f"Navigated back.\n{obs}"
            except Exception:
                pass
        return f"Navigated back in Ego Space #{self._active_space_id}."

    def wait_page(self, seconds: float = 2.0) -> str:
        sec = max(0.1, min(float(seconds), 30.0))
        script = f"""
{self._build_space_preamble()}
await page.waitForTimeout({int(sec * 1000)});
const title = await page.title();
const url = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===WAIT_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, snap }}));
"""
        code, out, err = self._run_script(script, timeout=sec + 8.0)
        combined = out + "\n" + err
        if "===WAIT_RESULT===" in combined:
            try:
                line = combined.split("===WAIT_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                obs = self._format_observation(data)
                return f"Waited {sec:.1f}s.\n{obs}"
            except Exception:
                pass
        return f"Waited {sec:.1f}s in Ego Space #{self._active_space_id}."

    def bring_to_foreground(self, url: Optional[str] = None) -> bool:
        """Bring the existing Ego Lite GUI window to the foreground (never launches a URL into a user space)."""
        self._is_foreground = True
        if not self._gui_exe:
            self._gui_exe = locate_ego_gui_executable()

        # Find existing visible Ego GUI window by process name (window title is the active webpage, not "Ego")
        try:
            import psutil
            import win32con
            import win32gui
            import win32process

            found_hwnds: List[int] = []

            def _enum_cb(hwnd, _):
                try:
                    if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        pname = psutil.Process(pid).name().lower()
                        if pname in ("ego.exe", "ego-browser.exe") or "ego" in pname:
                            found_hwnds.append(hwnd)
                except Exception:
                    pass
                return True

            win32gui.EnumWindows(_enum_cb, None)
            if found_hwnds:
                h = found_hwnds[0]
                win32gui.ShowWindow(h, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(h)
                return True
        except Exception as e:
            logger.debug(f"Could not focus existing Ego window: {e}")

        # If no visible Ego GUI window exists yet, launch Ego GUI WITHOUT passing any URL
        # so Ego never creates a duplicate user Space alongside JARVIS Workspace.
        if self._gui_exe and Path(self._gui_exe).is_file():
            try:
                subprocess.Popen([self._gui_exe], shell=False)
                return True
            except Exception as e:
                logger.error(f"Failed to launch Ego GUI executable: {e}")

        return self.open_browser(headed=False)

    def open_browser(self, headed: bool = True, timeout: Optional[float] = None) -> bool:
        """Launch or wake Ego Lite app lazily and poll until responsive."""
        if headed:
            return self.bring_to_foreground()

        if not self._exe:
            self._exe = locate_ego_executable()
        if not self._exe:
            return False

        try:
            ok, _ = self.check_health(timeout=2.0)
            if ok:
                return True
            subprocess.Popen([self._exe], shell=False)
            max_wait = timeout if timeout is not None else config_manager.get_ego_space_config().get("ego_open_timeout_seconds", 15.0)
            deadline = time.monotonic() + max(1.0, float(max_wait))
            while time.monotonic() < deadline:
                ok, _ = self.check_health(timeout=1.5, force=True)
                if ok:
                    return True
                time.sleep(0.2)
            return False
        except Exception as e:
            logger.error(f"Failed to open Ego Lite browser: {config_manager.redact_secret(str(e))}")
            return False

    def disconnect(self) -> None:
        """Release active task space and terminate warm session."""
        if self._active_space_id is not None:
            self.close_space(self._active_space_id)
            self._active_space_id = None
        self.reset_session()

    # ── Extended Agent Helpers ────────────────────────────────────────────────

    def extract_text(self, max_chars: int = 4000) -> str:
        """Extract clean readable text from the active page in Ego."""
        limit = max(500, min(int(max_chars), 16000))
        script = f"""
{self._build_space_preamble()}
const title = await page.title();
const url = await page.url();
const bodyText = await page.evaluate((lim) => {{
    const root = document.querySelector('main, article, [role="main"]') || document.body;
    const raw = (root && root.innerText) ? root.innerText : (document.body ? document.body.innerText : '');
    const cleaned = String(raw || '').replace(/\\n{{3,}}/g, '\\n\\n').trim();
    return cleaned.slice(0, lim);
}}, {limit});
console.log("===EXTRACT_TEXT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, text: bodyText }}));
"""
        code, out, err = self._run_script(script, timeout=12.0)
        combined = out + "\n" + err
        if "===EXTRACT_TEXT===" in combined:
            try:
                line = combined.split("===EXTRACT_TEXT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                if data.get("title") is not None:
                    self._last_title = data.get("title", "")
                if data.get("url") is not None:
                    self._last_url = data.get("url", "")
                txt = data.get("text") or "(Page has no visible text)"
                return f"Page: '{self._last_title}' ({self._last_url})\nExtracted Text:\n{txt}"
            except Exception:
                pass
        if code != 0:
            return f"[Ego Error] Text extraction failed: {err.strip() or combined.strip()}"
        return self.observe()

    def select_option(
        self,
        value: Optional[str] = None,
        label: Optional[str] = None,
        index: Optional[int] = None,
        selector: Optional[str] = None,
    ) -> str:
        """Select a dropdown option by value or label using Ego's page.selectOption."""
        target = ""
        fallback_loc = ""
        if index is not None:
            target = f"@{index}"
            elem = self._element_map.get(index)
            if elem:
                fallback_loc = elem.loc or ""
        elif selector:
            target = selector.strip()
        else:
            return "[Error] Provide 'index' or 'selector' for select_option."

        opt_payload: Any = {"label": label} if label is not None else (value if value is not None else "")
        target_repr = json.dumps(target)
        fallback_repr = json.dumps(fallback_loc)
        opt_repr = json.dumps(opt_payload)
        script = f"""
{self._build_space_preamble()}
try {{
    await page.selectOption({target_repr}, {opt_repr});
}} catch (primaryErr) {{
    const fb = {fallback_repr};
    if (fb) {{
        await page.selectOption(fb, {opt_repr});
    }} else {{
        throw primaryErr;
    }}
}}
await page.waitForTimeout(250);
const title = await page.title();
const url = await page.url();
const snap = await page.snapshot({{ scope: "only_within_viewport", includeActionMarks: true, includeStableLocator: true }});
console.log("===SELECT_RESULT===");
console.log(JSON.stringify({{ spaceId: activeSpaceId, pageLabel: activePageLabel, title, url, snap }}));
"""
        code, out, err = self._run_script(script, timeout=14.0)
        combined = out + "\n" + err
        if "===SELECT_RESULT===" in combined:
            try:
                line = combined.split("===SELECT_RESULT===")[1].strip().splitlines()[0]
                data = json.loads(line)
                obs = self._format_observation(data)
                return f"Selected option {opt_payload} on {target}.\n{obs}"
            except Exception:
                pass
        if code == 0:
            return f"Selected option {opt_payload} on {target}.\n{self.observe()}"
        return f"[Ego Error] selectOption failed: {err.strip() or combined.strip()}"

    def hand_off(self) -> str:
        """Hand control of the active Ego task space to the user for manual login/CAPTCHA/2FA."""
        script = f"""
{self._build_space_preamble()}
await task.handOff();
console.log("HANDED_OFF");
"""
        code, out, err = self._run_script(script, timeout=8.0)
        self.bring_to_foreground()
        if code == 0 or "HANDED_OFF" in (out + err):
            return (
                f"Handed off Ego Space #{self._active_space_id} to you. "
                "Please complete the manual step (login/CAPTCHA/2FA) in Ego and tell me when done."
            )
        return f"[Ego Error] handOff failed: {err.strip() or out.strip()}"

    def finish_space(self, keep_active: bool = False) -> str:
        """Finish the current Ego space, optionally keeping the active page open for the user."""
        keep_expr = "[activePageLabel]" if keep_active else "[]"
        script = f"""
{self._build_space_preamble()}
await task.finish({{ keep: {keep_expr} }});
const __bridge = globalThis.__jarvisEgoBridge;
if (__bridge && __bridge.tasks) {{
    __bridge.tasks.delete(`id:${{activeSpaceId}}`);
    __bridge.tasks.delete(`name:${{TARGET_SPACE_NAME}}`);
}}
console.log("SPACE_FINISHED");
"""
        code, out, err = self._run_script(script, timeout=8.0)
        if not keep_active:
            self._active_space_id = None
            self._active_page_label = ""
        if code == 0 or "SPACE_FINISHED" in (out + err):
            return "Finished JARVIS Ego workspace."
        return f"[Ego Error] finish_space failed: {err.strip() or out.strip()}"

    # ── Task Spaces Management ────────────────────────────────────────────────

    def create_space(self, name: str) -> SpaceInfo | str:
        clean_name = name.strip() or "JARVIS Workspace"
        name_repr = json.dumps(clean_name)
        script = f"""
const allSpaces = await listTaskSpaces();
const existing = allSpaces.find(s => s.name === {name_repr});
let task = null;
if (existing) {{
    if (existing.ownership === "user") {{
        task = await claimTaskSpace(existing.id);
    }} else if (existing.ownership === "agentDelegatedToUser") {{
        task = await takeOverTaskSpace(existing.id);
    }} else {{
        task = await useTaskSpace(existing.id);
    }}
}} else {{
    task = await createTaskSpace({name_repr});
}}
console.log("===SPACE_CREATED===");
console.log(JSON.stringify({{
    id: task.spaceId,
    name: task.name,
    ownership: task.ownership
}}));
"""
        code, out, err = self._run_script(script, timeout=10.0)
        combined = out + "\n" + err

        if "===SPACE_CREATED===" in combined:
            try:
                line = combined.split("===SPACE_CREATED===")[1].strip().splitlines()[0]
                data = json.loads(line)
                new_id = data.get("id")
                self._active_space_id = new_id
                self._active_space_name = clean_name
                return SpaceInfo(
                    id=new_id,
                    name=data.get("name", clean_name),
                    ownership=data.get("ownership", "agent"),
                    is_active=True,
                )
            except Exception as e:
                logger.debug(f"Error parsing space creation JSON: {e}")

        if code == 0:
            return f"Created Ego task space '{clean_name}'."
        return f"[Ego Error] Could not create space '{clean_name}': {err.strip() or out.strip()}"

    def switch_space(self, space_id: int | str) -> str:
        try:
            target_id = int(space_id)
        except ValueError:
            target_id = space_id

        self._active_space_id = target_id
        return f"Switched active Ego workspace to Space #{target_id}."

    def close_space(self, space_id: Optional[int | str] = None) -> str:
        target_id = space_id if space_id is not None else self._active_space_id
        if target_id is None:
            return "No active space to close."

        id_repr = json.dumps(target_id)
        script = f"""
const spaces = await listTaskSpaces();
const sEntry = spaces.find(s => s.id === {id_repr});
if (sEntry) {{
    const task = await taskSpace({id_repr});
    await task.finish({{ keep: [] }});
    console.log("SPACE_CLOSED");
}} else {{
    console.log("SPACE_NOT_FOUND");
}}
"""
        code, out, err = self._run_script(script, timeout=8.0)
        if self._active_space_id == target_id:
            self._active_space_id = None
        return f"Closed Ego task space #{target_id}."

    def list_spaces(self) -> List[SpaceInfo]:
        script = """
const spaces = await listTaskSpaces();
console.log("===SPACES_LIST===");
console.log(JSON.stringify(spaces));
"""
        code, out, err = self._run_script(script, timeout=8.0)
        combined = out + "\n" + err
        spaces: List[SpaceInfo] = []

        if "===SPACES_LIST===" in combined:
            try:
                line = combined.split("===SPACES_LIST===")[1].strip().splitlines()[0]
                raw_list = json.loads(line)
                for sp in raw_list:
                    spaces.append(
                        SpaceInfo(
                            id=sp.get("id"),
                            name=sp.get("name") or f"Space {sp.get('id')}",
                            ownership=sp.get("ownership", "user"),
                            profile_id=sp.get("profileId", ""),
                            profile_name=sp.get("profileName", ""),
                            is_active=(sp.get("id") == self._active_space_id),
                            recent_titles=sp.get("recentTabTitles", []),
                        )
                    )
            except Exception:
                pass
        return spaces
