"""
plugins/gmail_status.py — Background Gmail status checker using Ego browser automation.

Checks Gmail via the Ego (`provider="ego"`) browser engine in the background
and displays the summary in JARVIS's search/content display (`player.show_content`).
"""

from __future__ import annotations

import logging
import threading
import urllib.parse

logger = logging.getLogger("gmail_status")

GMAIL_BASE_URL = "https://mail.google.com/mail/u/0"

PLUGIN = {
    "name": "gmail_status",
    "description": (
        "Check the user's Gmail email status (unread count and recent inbox messages) "
        "in the background using Ego browser automation and display the results "
        "in the JARVIS search/content display."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "query": {
                "type": "STRING",
                "description": "Gmail search query (default: 'in:inbox is:unread').",
            },
        },
        "required": [],
    },
}


def _is_browser_gmail_enabled() -> bool:
    """Return True only if check_gmail is enabled and a browser-access Gmail account is selected."""
    try:
        from memory.config_manager import get_google_accounts_metadata, get_startup_actions_config

        cfg = get_startup_actions_config()
        if not cfg.get("check_gmail", True):
            return False
        accounts = [str(a).strip().lower() for a in (cfg.get("gmail_accounts") or [])]
        meta = {str(k).strip().lower(): v for k, v in get_google_accounts_metadata().items()}
        return any(meta.get(a, {}).get("access") == "browser" for a in accounts)
    except Exception:
        return False


def fetch_gmail_status(query: str = "in:inbox is:unread") -> str:
    """Fetch Gmail status in the background using headless Ego browser automation."""
    if not _is_browser_gmail_enabled():
        return "Browser email checking is disabled because no browser Gmail account is selected in startup actions."
    try:
        from actions.browser import get_browser_provider_manager, get_ego_space_manager

        target_url = f"{GMAIL_BASE_URL}/#search/{urllib.parse.quote_plus(query)}"
        mgr = get_browser_provider_manager()
        mgr.open_url(target_url, new_tab=True, reuse_if_open=True, foreground=False, purpose="gmail_status")
        prov = mgr.get_provider("ego")
        get_ego_space_manager().ensure_space(provider=prov)
        if hasattr(prov, "_run_script") and hasattr(prov, "_build_space_preamble"):
            js_body = f"""
{prov._build_space_preamble()}
await page.goto({target_url!r}, {{ waitUntil: 'domcontentloaded', timeout: 15000 }});
try {{ await page.waitForSelector('tr.zA, div[role="main"]', {{ timeout: 5000 }}); }} catch (_) {{}}
const summary = await page.evaluate(() => {{
    const rows = Array.from(document.querySelectorAll('tr.zA'));
    if (rows.length > 0) {{
        return rows.slice(0, 10).map((r, i) => {{
            const sender = (r.querySelector('.yW, .zF') || {{}}).innerText || '';
            const subj = (r.querySelector('.bog, .y6') || {{}}).innerText || '';
            const time = (r.querySelector('.xW') || {{}}).innerText || '';
            return `${{i + 1}}. From: ${{sender.trim()}} | Subject: ${{subj.trim()}} (${{time.trim()}})`;
        }}).join('\\n');
    }}
    return (document.body && document.body.innerText || '').slice(0, 1500);
}});
console.log("===GMAIL_START===");
console.log(summary || '');
console.log("===GMAIL_END===");
"""
            rc, out, err = prov._run_script(js_body, timeout=20.0)
            combined = (out or "") + "\n" + (err or "")
            if "===GMAIL_START===" in combined and "===GMAIL_END===" in combined:
                start = combined.find("===GMAIL_START===") + len("===GMAIL_START===")
                end = combined.find("===GMAIL_END===")
                extracted = combined[start:end].strip()
                if extracted:
                    return extracted

        return "No unread emails found in Gmail."
    except Exception as e:
        logger.warning("Gmail status check failed: %s", e)
        return f"Could not check Gmail via Ego: {e}"


def read_gmail_message(target: str = "") -> str:
    """Open and read a Gmail message in Ego by 1-based index or subject/sender keyword."""
    if not _is_browser_gmail_enabled():
        return "Browser email checking is disabled because no browser Gmail account is selected in startup actions."
    try:
        from actions.browser import get_browser_provider_manager, get_ego_space_manager

        prov = get_browser_provider_manager().get_active_provider()
        if getattr(prov, "name", "") == "ego":
            get_ego_space_manager().ensure_space(provider=prov)
        if not (hasattr(prov, "_run_script") and hasattr(prov, "_build_space_preamble")):
            return "Ego browser provider is not available to read the email."

        import json as _json
        target_js = _json.dumps(str(target or "").strip())
        js_body = f"""
{prov._build_space_preamble()}
const target = {target_js};
const clicked = await page.evaluate((t) => {{
    const rows = Array.from(document.querySelectorAll('tr.zA'));
    if (rows.length === 0) return false;
    let chosen = rows[0];
    const idx = parseInt(t, 10);
    if (!isNaN(idx) && idx >= 1 && idx <= rows.length) {{
        chosen = rows[idx - 1];
    }} else if (t) {{
        const needle = t.toLowerCase();
        for (const r of rows) {{
            if ((r.innerText || '').toLowerCase().includes(needle)) {{
                chosen = r;
                break;
            }}
        }}
    }}
    chosen.click();
    return true;
}}, target);
if (!clicked) {{
    console.log("===GMAIL_READ_START===");
    console.log("No email rows found on the current Gmail page.");
    console.log("===GMAIL_READ_END===");
}} else {{
    await page.waitForTimeout(2000);
    const content = await page.evaluate(() => {{
        const subj = (document.querySelector('h2.hP') || {{}}).innerText || '';
        const sender = (document.querySelector('span.gD') || {{}}).innerText || '';
        const bodies = Array.from(document.querySelectorAll('div.a3s'));
        const bodyText = bodies.map(b => b.innerText).join('\\n---\\n') ||
            ((document.querySelector('div[role="main"]') || {{}}).innerText || '');
        return `Subject: ${{subj.trim()}}\\nFrom: ${{sender.trim()}}\\n\\n${{bodyText.trim().slice(0, 3000)}}`;
    }});
    console.log("===GMAIL_READ_START===");
    console.log(content || '');
    console.log("===GMAIL_READ_END===");
}}
"""
        rc, out, err = prov._run_script(js_body, timeout=20.0)
        combined = (out or "") + "\n" + (err or "")
        if "===GMAIL_READ_START===" in combined and "===GMAIL_END===" not in combined:
            pass
        if "===GMAIL_READ_START===" in combined and "===GMAIL_READ_END===" in combined:
            start = combined.find("===GMAIL_READ_START===") + len("===GMAIL_READ_START===")
            end = combined.find("===GMAIL_READ_END===")
            extracted = combined[start:end].strip()
            if extracted:
                return extracted
        return "Could not extract the email body from Gmail."
    except Exception as e:
        logger.warning("Gmail read failed: %s", e)
        return f"Could not read Gmail message via Ego: {e}"


def check_and_display(
    player=None,
    query: str = "in:inbox is:unread",
) -> str:
    """Run the Gmail check and push the result to `player.show_content`."""
    summary = fetch_gmail_status(query=query)
    if player is not None:
        try:
            player.show_content("Gmail Status", summary)
        except Exception as e:
            logger.debug("show_content failed: %s", e)
    return summary


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Plugin entry point: checks Gmail in a background thread using Ego."""
    try:
        p = parameters or {}
        query = str(p.get("query") or "in:inbox is:unread").strip()

        threading.Thread(
            target=check_and_display,
            args=(player, query),
            daemon=True,
            name="jarvis-gmail-status",
        ).start()

        return "Checking your Gmail status in the background using Ego. I'll show it on screen shortly."
    except Exception as e:
        return f"Failed to start Gmail status check: {e}"
