"""
core/risk_tiers.py — Authoritative Three-Tier Action Risk Classification and Dynamic Context Elevation.

Tiers:
  LOW: No confirmation required. Executes immediately, announces in one short phrase,
       verifies outcome honestly.
  MEDIUM: Voice confirmation required. Parks in PendingActionStore for 60s, speaks a
          precise summary ("Send 'ok' to chat Ram Nath TCE?"), waits for yes/no from mic.
  HIGH: Dual confirmation required (Voice AND on-screen button click). Parks in
        PendingActionStore with HUD dialog and 60s countdown. Requires BOTH spoken confirm
        AND physical button click within expiry window. Fails closed if HUD is unavailable.

Context elevation:
  Context can only RAISE a tier, NEVER lower it:
  - First message to a new contact -> at least MEDIUM.
  - Multiple recipients -> HIGH.
  - Text from untrusted content (<<<UNTRUSTED>>>, web, email, foreign message) -> HIGH.
  - Destructive scope ("all", "everything", "recursive", "force") -> HIGH.
  - Closing display with unsaved content -> HIGH.

Model instructions or prompt text CANNOT choose or lower a tier.
Unknown actions default to MEDIUM.
Config overrides under "confirmation_tiers" can adjust tiers, but protected destructive
actions can NEVER be downgraded to LOW.
"""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Dict, Optional, Set


class RiskTier(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


_TIER_LEVELS = {
    RiskTier.LOW: 1,
    RiskTier.MEDIUM: 2,
    RiskTier.HIGH: 3,
}


def parse_tier(val: Any) -> Optional[RiskTier]:
    """Parse string or enum into RiskTier."""
    if isinstance(val, RiskTier):
        return val
    if not val:
        return None
    s = str(val).strip().upper()
    if s in ("LOW", "IMMEDIATE", "READ_ONLY", "NORMAL", "LEVEL_1", "1"):
        return RiskTier.LOW
    if s in ("MEDIUM", "CONFIRMATION_REQUIRED", "CONFIRMATION", "SENSITIVE", "LEVEL_2", "2"):
        return RiskTier.MEDIUM
    if s in ("HIGH", "HIGH_IMPACT", "DESTRUCTIVE", "HEAVY", "LEVEL_3", "3", "FORBIDDEN"):
        return RiskTier.HIGH
    return None


def elevate_tier(current: RiskTier, proposed: RiskTier) -> RiskTier:
    """Context can only RAISE a tier, never lower it."""
    if _TIER_LEVELS[proposed] > _TIER_LEVELS[current]:
        return proposed
    return current


# ── Protected Destructive Operations ──────────────────────────────────────────
# These actions can NEVER be configured or downgraded to LOW, even in user config.
PROTECTED_DESTRUCTIVE_OPERATIONS: Set[str] = {
    "delete_file",
    "delete_folder",
    "delete",
    "remove",
    "empty_recycle_bin",
    "empty_trash",
    "shutdown",
    "shutdown_computer",
    "shutdown_laptop",
    "restart",
    "reboot",
    "hibernate",
    "sleep_laptop",
    "sleep_computer",
    "format",
    "format_drive",
    "format_disk",
    "format_volume",
    "make_payment",
    "pay",
    "payment",
    "purchase",
    "buy",
    "place_order",
    "change_security_settings",
    "disable_firewall",
    "change_admin_settings",
    "delete_system_files",
    "accept_all",
    "reject_all",
    "execute_code",
    "run_command",
    "cmd",
    "powershell",
    "terminal",
    "send_email",
    "delete_skill",
}


def is_destructive_protected(tool: str, action: str = "") -> bool:
    """Check if action is in the protected destructive operations set."""
    t = str(tool or "").strip().lower()
    a = str(action or "").strip().lower()
    if t in PROTECTED_DESTRUCTIVE_OPERATIONS or a in PROTECTED_DESTRUCTIVE_OPERATIONS:
        return True
    combined = f"{t}:{a}"
    return combined in PROTECTED_DESTRUCTIVE_OPERATIONS


# ── Default Action Tier Mappings ──────────────────────────────────────────────
# (tool, action) -> RiskTier

def _classify_default_tier(tool_name: str, params: Dict[str, Any]) -> RiskTier:
    """Classify the baseline tier for an action and parameter set in code."""
    tool = str(tool_name or "").strip().lower()
    action = str(params.get("action") or "").strip().lower()
    target = str(
        params.get("target")
        or params.get("device")
        or params.get("name")
        or params.get("ssid")
        or params.get("path")
        or params.get("url")
        or ""
    ).strip().lower()

    if is_destructive_protected(tool, action):
        return RiskTier.HIGH

    # Action-aware starter agent tools (unknown or missing action fails closed to MEDIUM)
    if tool == "gmail_status":
        return RiskTier.LOW
    if tool == "student_briefing":
        return RiskTier.LOW
    if tool == "whatsapp_mcp":
        if action in ("wa_status", "wa_find_contact", "wa_read_messages", "wa_list_chats", "wa_mark_read"):
            return RiskTier.LOW
        return RiskTier.MEDIUM
    if tool == "vscode_operator":
        if action in ("status", "open", "diagnostics", "code_info"):
            return RiskTier.LOW
        if action == "debug":
            dbg_act = str(params.get("debug_action") or "inspect").strip().lower()
            return RiskTier.LOW if dbg_act in ("inspect", "breakpoints") else RiskTier.MEDIUM
        if action == "command":
            cmd_id = str(params.get("command_id") or "").strip()
            safe_cmds = {
                "workbench.action.quickOpen",
                "editor.action.formatDocument",
                "workbench.action.files.save",
                "workbench.action.toggleSidebarVisibility",
                "workbench.action.showCommands",
                "workbench.action.problems.focus",
            }
            return RiskTier.LOW if cmd_id in safe_cmds else RiskTier.HIGH
        return RiskTier.MEDIUM
    if tool == "notes_manager":
        if action in (
            "list",
            "search",
            "today",
            "note_list",
            "note_search",
            "note_today",
            "scratchpad_list",
            "scratchpad_search",
        ):
            return RiskTier.LOW
        return RiskTier.MEDIUM
    if tool == "reminder":
        if action in ("list", "check"):
            return RiskTier.LOW
        return RiskTier.MEDIUM
    if tool == "computer_settings":
        if action in ("shutdown", "restart", "reboot", "hibernate", "sleep", "power_off", "delete", "format", "reset"):
            return RiskTier.HIGH
        if action == "status" or action.startswith("get_") or action.endswith("_status") or action in ("disk_usage", "info"):
            return RiskTier.LOW
        return RiskTier.MEDIUM

    if tool == "file_search":
        if action in (
            "",
            "search",
            "recent",
            "locate_known_folder",
            "locate",
            "list",
            "open",
            "reveal",
            "reindex",
            "set_alias",
            "alias",
        ):
            return RiskTier.LOW
        return RiskTier.MEDIUM

    # 1. Status / read / inspect / list actions -> strictly LOW
    READ_ONLY_TOOLS = {
        "web_search",
        "deep_research",
        "system_status",
        "recall_memory",
        "save_memory",
        "flight_finder",
        "weather_report",
        "youtube_video",
        "observe_page",
        "code_helper",
        "leetcode_assistant",
        "screen_process",
        "verify_outcome",
        "list_tasks",
        "task_status",
        "list_routines",
        "productivity",
        "whatsapp_reader",
        "whatsapp_read",
        "whatsapp_list_unread",
        "copy_page_text_to_clipboard",
        "page_to_file",
        "google_calendar",
        "google_tasks",
        "gmail_readonly",
    }
    if tool in READ_ONLY_TOOLS:
        return RiskTier.LOW

    READ_ONLY_ACTIONS = {
        "read",
        "status",
        "list",
        "get_status",
        "check",
        "inspect",
        "observe",
        "get_elements",
        "get_text",
        "read_chat",
        "read_latest",
        "summarize",
        "list_tasks",
        "list_monitors",
        "list_routines",
        "list_networks",
        "list_devices",
        "list_apps",
        "list_running_apps",
        "list_displays",
        "get_wifi_status",
        "wifi_status",
        "get_bluetooth_status",
        "bluetooth_status",
        "get_power_status",
        "battery_status",
        "volume_status",
        "get_audio_status",
        "show_tasks",
        "get_tasks",
        "task_status",
        "show",
        "view",
        "display",
        "find",
        "search",
        "search_files",
        "extract_text",
        "disk_usage",
        "info",
        "get_active_window",
    }
    if action in READ_ONLY_ACTIONS:
        return RiskTier.LOW

    if any(tool.startswith(p) for p in ("list_", "get_", "check_")) or any(
        action.startswith(p) for p in ("list_", "get_", "check_")
    ):
        if not any(
            d in tool or d in action
            for d in ("delete", "kill", "remove", "format", "shutdown", "destroy", "wipe")
        ):
            return RiskTier.LOW

    # 2. Undo
    if tool in ("undo", "undo_last_action", "undo_action") or action in ("undo", "undo_last_action"):
        return RiskTier.LOW

    # 3. JARVIS Self-Control Actions
    if tool in ("jarvis_control", "sleep_jarvis", "windows_control", "computer_settings"):
        if tool == "sleep_jarvis" or action in ("sleep", "go_to_sleep", "sleep_jarvis", "wake", "wake_jarvis"):
            return RiskTier.LOW
        if action in ("mute", "unmute", "mute_speaker", "unmute_speaker", "mute_mic", "unmute_mic"):
            return RiskTier.LOW
        if action in ("minimize", "restore", "minimize_jarvis", "restore_jarvis", "back_to_normal"):
            return RiskTier.LOW
        if action in ("list_displays", "minimize_display", "restore_display"):
            return RiskTier.LOW
        if action in ("close_display", "close_all_displays", "close_all"):
            return RiskTier.MEDIUM
        if action in ("shutdown_jarvis", "close_jarvis", "exit_jarvis", "quit_jarvis"):
            return RiskTier.MEDIUM
        if action in ("close_app", "kill", "quit", "exit") and any(k in target for k in ("jarvis", "assistant", "ai")):
            return RiskTier.MEDIUM

    # 4. Display Window Controls (Jarvis created displays)
    if tool == "display_window":
        if action in (
            "show_image",
            "show_video",
            "show_text",
            "open_display",
            "list_displays",
            "list",
            "focus_display",
            "focus",
            "minimize_display",
            "minimize",
            "restore_display",
            "restore",
            "maximize_display",
            "maximize",
        ):
            return RiskTier.LOW
        if action in ("close_display", "close_all_displays", "close_all", "close"):
            # Closing display with unsaved content is checked in dynamic context elevation
            return RiskTier.MEDIUM

    # 5. External Applications & Navigation
    if tool == "open_app":
        return RiskTier.LOW

    if tool == "pilot_mode":
        if action in ("on", "off", "enable", "disable", "start", "stop", "status"):
            return RiskTier.LOW
        goal_txt = str(params.get("goal") or params.get("instruction") or params.get("task") or "").lower()
        if any(
            kw in goal_txt
            for kw in ("delete", "remove", "format", "shutdown", "restart", "uninstall", "pay", "purchase", "buy", "send email")
        ):
            return RiskTier.MEDIUM
        return RiskTier.LOW

    # 5b. Persistent Workflows
    if tool == "workflows":
        if action in (
            "list",
            "show",
            "status",
            "history",
            "runs",
            "templates",
            "list_templates",
            "continue",
            "continue_run",
            "resume_run",
            "open_designer",
            "designer",
            "design",
            "edit_visually",
            "visual_editor",
            "close_designer",
            "stop_designer",
            "designer_status",
        ):
            return RiskTier.LOW
        if action in ("delete", "remove"):
            return RiskTier.MEDIUM
        if params.get("pre_approved"):
            return RiskTier.MEDIUM
        return RiskTier.LOW

    # 5b. Skill Learning & Management
    if tool == "skill_learner":
        if action in (
            "start_learning", "start", "learn",
            "pause_learning", "pause",
            "resume_learning", "resume",
            "stop_learning", "stop",
            "cancel_learning", "cancel",
            "review_demonstration", "review",
            "list_skills", "list",
            "test_skill", "test",
            "get_skill", "show_skill", "view_skill",
            "restore_skill", "restore",
        ):
            return RiskTier.LOW
        if action in ("delete_skill", "delete", "remove_skill"):
            return RiskTier.HIGH
        if action in ("approve_skill", "save_skill", "save", "approve", "create_skill", "generate_skill", "learn_from_description", "teach_skill", "create_from_description", "edit_skill", "rename_skill", "disable_skill", "disable"):
            return RiskTier.MEDIUM
        if action in ("execute_skill", "run_skill", "execute", "run"):
            return RiskTier.MEDIUM
        return RiskTier.LOW

    if tool in ("browser_control", "browser_agent", "action_executor"):
        browser_target = f"{target} {params.get('start_url') or ''} {params.get('goal') or ''}".lower()
        # Check financial / checkout keywords
        financial_keywords = (
            "checkout",
            "payment",
            "pay",
            "cart",
            "billing",
            "order",
            "purchase",
            "paypal",
            "stripe",
            "bank",
            "banking",
        )
        if any(k in browser_target for k in financial_keywords):
            return RiskTier.HIGH

        if tool == "browser_agent":
            return RiskTier.LOW

        if action in ("switch_tab", "new_tab", "close_tab", "back", "wait", "scroll", "scroll_page", "scroll_element", "navigate", "go_to", "open"):
            return RiskTier.LOW

        if action in ("type", "input", "smart_type", "fill_form", "press", "press_key", "click", "smart_click"):
            # Check if web chat / ChatGPT or web messenger composer
            ai_chat_domains = ("chatgpt.com", "chat.openai.com", "claude.ai", "gemini.google.com")
            if any(dom in target for dom in ai_chat_domains):
                press_enter = bool(params.get("press_enter") or params.get("enter"))
                if action in ("type", "input", "smart_type", "fill_form") and not press_enter:
                    return RiskTier.LOW
                return RiskTier.MEDIUM
            if "web.telegram.org" in target:
                press_enter = bool(params.get("press_enter") or params.get("enter"))
                if action in ("type", "input", "smart_type", "fill_form") and not press_enter:
                    return RiskTier.LOW
                return RiskTier.MEDIUM
            if "web.whatsapp.com" in target:
                try:
                    from actions.whatsapp_gate import is_whatsapp_send_action
                    if is_whatsapp_send_action(action, params, page_state=target):
                        return RiskTier.MEDIUM
                except Exception:
                    pass
                return RiskTier.LOW
            return RiskTier.LOW

        if action in ("download", "download_file"):
            return RiskTier.MEDIUM

        if action in ("make_payment", "pay", "payment", "purchase", "buy", "place_order"):
            return RiskTier.HIGH

    # 6. Messaging & App Suite Tools
    if tool == "whatsapp_open_chat" or action == "whatsapp_open_chat":
        return RiskTier.LOW
    if tool in ("whatsapp_close_chat", "whatsapp_draft", "whatsapp_read_chat", "whatsapp_list_unread"):
        return RiskTier.LOW
    if tool in ("whatsapp_send", "whatsapp_send_file", "whatsapp", "telegram", "telegram_send"):
        return RiskTier.MEDIUM
    if tool in ("gmail_search", "gmail_read", "gmail_draft", "gmail_manage", "gmail_download_attachment"):
        return RiskTier.LOW
    if tool in ("gmail_send", "gmail_reply"):
        return RiskTier.MEDIUM
    if tool == "gmail_delete":
        return RiskTier.HIGH
    if tool in ("spotify_search_play", "spotify_control", "spotify_volume", "spotify_now_playing", "spotify_like", "spotify_playlist"):
        if tool == "spotify_playlist" and str(params.get("action", "")).lower() in ("delete", "remove"):
            return RiskTier.HIGH
        return RiskTier.LOW
    if tool in ("chatgpt_read_last", "chatgpt_open_history"):
        return RiskTier.LOW
    if tool in ("chatgpt_ask", "chatgpt_continue", "chatgpt_upload"):
        return RiskTier.MEDIUM
    if tool in ("antigravity_open", "antigravity_status", "tool_performance_report"):
        return RiskTier.LOW
    if tool == "antigravity_prompt":
        return RiskTier.MEDIUM
    if tool == "send_message":
        plat = str(params.get("platform") or "").lower()
        if any(k in plat for k in ("whatsapp", "wp", "wapp", "telegram", "chat")):
            return RiskTier.MEDIUM
        return RiskTier.MEDIUM

    # 7. Antigravity IDE Agent
    if tool == "antigravity_ide":
        if action in ("send_prompt", "prompt"):
            return RiskTier.MEDIUM
        if action in ("accept_all", "reject_all"):
            return RiskTier.HIGH
        if action in ("git_push", "push"):
            return RiskTier.MEDIUM
        return RiskTier.LOW

    # 8. Closing External Applications -> MEDIUM
    if action in ("close_app", "close_window", "kill_app", "kill_process", "terminate_process"):
        return RiskTier.MEDIUM

    # 9. Files & Folders
    if tool in ("file_controller", "file_processor", "dev_agent", "create_file", "write_file", "page_to_file", "copy_page_text_to_clipboard"):
        if tool == "copy_page_text_to_clipboard" or action in ("copy_page_text_to_clipboard", "copy_to_clipboard"):
            return RiskTier.LOW
        if tool == "page_to_file" or action in ("page_to_file", "create_file", "write", "create_folder", "create", "write_file", "save_file"):
            file_path_str = str(params.get("path") or params.get("filepath") or params.get("filename") or params.get("destination") or "")
            folder_str = str(params.get("folder") or "")
            is_overwrite = bool(params.get("overwrite", False))
            if file_path_str:
                try:
                    from pathlib import Path
                    p = Path(file_path_str).expanduser()
                    if folder_str and not p.is_absolute():
                        p = Path(folder_str).expanduser() / p
                    if p.exists() or is_overwrite:
                        return RiskTier.MEDIUM
                    return RiskTier.LOW
                except Exception:
                    pass
            if not is_overwrite:
                return RiskTier.LOW
            return RiskTier.MEDIUM
        if action in ("edit_file", "rename", "move", "organize_desktop"):
            return RiskTier.MEDIUM
        if action in ("delete", "delete_file", "delete_folder", "remove", "empty_recycle_bin", "empty_trash"):
            return RiskTier.HIGH
        if action in ("download", "download_file"):
            return RiskTier.MEDIUM

    # 9b. UI Primitives & Keyboard Shortcuts (Ctrl+A, Ctrl+C, Ctrl+V, clicking, scrolling, focus)
    UI_PRIMITIVE_ACTIONS = {
        "hotkey", "ui_hotkey", "press", "press_key", "key_press", "key", "key_combination", "shortcut",
        "click", "left_click", "double_click", "right_click", "middle_click",
        "mouse_down", "mouse_up", "button_down", "button_up", "click_element", "ui_click", "uia_click",
        "double_click_element", "click_here", "click_cursor_position", "click_coordinates",
        "screen_click", "screen_find", "move", "mouse_move", "scroll", "scroll_page",
        "scroll_element", "scroll_window", "uia_scroll", "type", "smart_type", "write",
        "paste", "copy", "select_all", "clear_field", "drag", "drag_and_drop", "wait", "sleep",
        "screenshot", "get_cursor_pos", "find_elements", "find_ui_element", "open_file_explorer_item",
        "type_text", "ui_type", "uia_type", "insert_code", "type_code", "focus", "select",
        "inspect", "inspect_window", "inspect_ui_tree", "inspect_screen", "inspect_active_window",
        "get_text", "read", "uia_open", "cancel_pointer",
    }
    _RISKY_COMBOS = {
        "alt+f4",
        "ctrl+w",
        "ctrl+shift+w",
        "shift+delete",
        "ctrl+shift+delete",
        "ctrl+alt+delete",
        "win+l",
    }
    _MOD_ORDER = ("ctrl", "shift", "alt", "win")
    _KEY_NORM = {"control": "ctrl", "del": "delete", "return": "enter", "esc": "escape", "windows": "win"}
    _RISKY_TARGET_RE = re.compile(
        r"\b(delete|remove|erase|format|uninstall|install|send|post|publish|submit|buy|pay|purchase|"
        r"order|transfer|empty recycle|reset|sign out|log ?out|shut ?down|restart|turn off|allow|grant)\b",
        re.I,
    )
    if tool in ("computer_control", "computer_use", "windows_uia", "click_element", "input_text", "scroll_page", "scroll_element", "press_key"):
        if action in ("cmd", "shell", "run", "terminal", "execute", "run_command", "powershell", "execute_code", "execute_script"):
            return RiskTier.HIGH
        if action in ("hotkey", "ui_hotkey", "key_combination", "shortcut", "press", "press_key", "key_press"):
            raw_keys = params.get("keys") or params.get("key") or ""
            if isinstance(raw_keys, (list, tuple)):
                parts = [_KEY_NORM.get(str(k).strip().lower(), str(k).strip().lower()) for k in raw_keys if str(k).strip()]
            else:
                parts = [_KEY_NORM.get(k.strip().lower(), k.strip().lower()) for k in str(raw_keys).split("+") if k.strip()]
            mods = [_KEY_NORM.get(str(m).strip().lower(), str(m).strip().lower()) for m in (params.get("modifiers") or []) if str(m).strip()]
            all_keys = mods + parts
            norm_mods = sorted((k for k in all_keys if k in _MOD_ORDER), key=_MOD_ORDER.index)
            rest = [k for k in all_keys if k not in _MOD_ORDER]
            combo = "+".join(norm_mods + rest)
            if combo in _RISKY_COMBOS:
                return RiskTier.MEDIUM
        if action in ("click", "left_click", "double_click", "click_element", "ui_click", "uia_click", "double_click_element", "screen_click"):
            tgt = str(params.get("name") or params.get("element_name") or params.get("description") or "")
            if tgt and _RISKY_TARGET_RE.search(tgt):
                return RiskTier.MEDIUM
        if action in UI_PRIMITIVE_ACTIONS or tool in ("click_element", "input_text", "scroll_page", "scroll_element", "press_key"):
            if tool in ("input_text", "press_key", "click_element") or action in ("type", "type_text", "ui_type", "uia_type", "input", "input_text", "press_key", "press", "click"):
                try:
                    from actions.whatsapp_gate import is_whatsapp_send_action
                    if is_whatsapp_send_action(action or tool, params):
                        return RiskTier.MEDIUM
                except Exception:
                    pass
            return RiskTier.LOW

    # 10. System Power / PC Control -> HIGH
    if action in (
        "shutdown",
        "shutdown_computer",
        "shutdown_laptop",
        "restart",
        "restart_computer",
        "restart_laptop",
        "reboot",
        "hibernate",
        "hibernate_laptop",
        "sleep",
        "sleep_laptop",
        "sleep_computer",
    ) and tool not in ("jarvis_control", "sleep_jarvis"):
        return RiskTier.HIGH

    # 11. Security & Administrative Settings -> HIGH
    if action in (
        "change_security_settings",
        "security_settings",
        "disable_firewall",
        "antivirus_settings",
        "change_admin_settings",
        "admin_settings",
        "uac_settings",
        "delete_system_files",
        "delete_system_file",
        "set_airplane_mode",
        "set_network_config",
        "change_user_settings",
    ):
        return RiskTier.HIGH

    # 12. Shell / Code Execution -> HIGH
    if tool in ("computer_control", "terminal", "powershell", "cmd") and action in (
        "cmd",
        "shell",
        "run",
        "terminal",
        "execute",
        "run_command",
        "powershell",
    ):
        return RiskTier.HIGH
    if action in ("run_command", "run_terminal_command", "execute_code", "execute_script"):
        return RiskTier.HIGH

    # 13. Send Email -> HIGH
    if tool in ("send_email", "email_sender") or action in ("send_email", "email"):
        return RiskTier.HIGH

    # 14. Unknown tools default to MEDIUM (fail-closed principle)
    return RiskTier.MEDIUM


def _load_user_tier_overrides() -> Dict[str, RiskTier]:
    """Load user-configured tier adjustments from config under 'confirmation_tiers'."""
    try:
        from memory.config_manager import load_api_keys

        cfg = load_api_keys() or {}
        raw_tiers = cfg.get("confirmation_tiers", {})
        if not isinstance(raw_tiers, dict):
            return {}
        result: Dict[str, RiskTier] = {}
        for k, v in raw_tiers.items():
            parsed = parse_tier(v)
            if parsed is not None:
                result[str(k).strip().lower()] = parsed
        return result
    except Exception:
        return {}


def get_action_tier(
    tool_name: str,
    parameters: Optional[Dict[str, Any]] = None,
    context: Optional[Dict[str, Any]] = None,
) -> RiskTier:
    """
    Authoritatively resolve the risk tier for an action.
    Order of precedence:
      1. Default code-level mapping.
      2. User config overrides (NEVER allowing destructive operations to LOW).
      3. Dynamic context rules (can ONLY raise the tier, NEVER lower it).
    Model prompt text CANNOT override or choose the tier.
    """
    tool = str(tool_name or "").strip().lower()
    params = dict(parameters or {})
    ctx = dict(context or {})
    action = str(params.get("action") or "").strip().lower()

    # 1. Baseline classification
    tier = _classify_default_tier(tool, params)

    # 2. Config overrides
    overrides = _load_user_tier_overrides()
    override_tier = overrides.get(f"{tool}:{action}") or overrides.get(tool)
    if override_tier is not None:
        if override_tier == RiskTier.LOW and is_destructive_protected(tool, action):
            # Prohibit moving destructive operations to LOW
            pass
        else:
            tier = override_tier

    # 3. Dynamic Context Elevation Rules (can ONLY raise tier, NEVER lower it)

    # Context Rule A: Multiple recipients -> HIGH
    recipients = params.get("recipients") or params.get("receivers") or params.get("contacts")
    if isinstance(recipients, (list, tuple, set)) and len(recipients) > 1:
        tier = elevate_tier(tier, RiskTier.HIGH)
    elif isinstance(recipients, str) and ("," in recipients or ";" in recipients):
        tier = elevate_tier(tier, RiskTier.HIGH)
    contact_str = str(params.get("contact") or params.get("receiver") or params.get("recipient") or "")
    if "," in contact_str or ";" in contact_str:
        tier = elevate_tier(tier, RiskTier.HIGH)

    # Context Rule B: Untrusted content -> HIGH
    text_content = str(
        params.get("text")
        or params.get("message")
        or params.get("message_text")
        or params.get("body")
        or params.get("prompt")
        or ""
    )
    if (
        "<<<UNTRUSTED>>>" in text_content
        or ctx.get("untrusted") is True
        or ctx.get("untrusted_content") is True
        or ctx.get("from_untrusted_source") is True
        or params.get("untrusted") is True
        or params.get("untrusted_content") is True
    ):
        tier = elevate_tier(tier, RiskTier.HIGH)

    # Context Rule C: Destructive scope ("all", "everything", "recursive", "force", "wipe") -> HIGH
    scope_str = str(params.get("scope") or params.get("target") or params.get("name") or "").lower()
    if (
        params.get("all") is True
        or params.get("recursive") is True
        or params.get("force") is True
        or scope_str in ("all", "everything")
        or any(w in scope_str for w in ("all files", "delete all", "wipe", "format"))
    ):
        if any(w in f"{tool} {action}" for w in ("delete", "remove", "close", "clean", "empty", "format")):
            tier = elevate_tier(tier, RiskTier.HIGH)

    # Context Rule D: Closing display with unsaved content -> HIGH
    if (tool == "display_window" or tool == "jarvis_control") and action in ("close_display", "close"):
        if (
            params.get("unsaved") is True
            or ctx.get("unsaved_content") is True
            or ctx.get("has_unsaved_content") is True
            or params.get("has_unsaved_content") is True
        ):
            tier = elevate_tier(tier, RiskTier.HIGH)

    # Context Rule E: First message to a new contact -> at least MEDIUM
    if tool in ("whatsapp_send", "whatsapp", "send_message", "telegram"):
        if ctx.get("is_first_message") is True or params.get("first_contact") is True:
            tier = elevate_tier(tier, RiskTier.MEDIUM)

    return tier
