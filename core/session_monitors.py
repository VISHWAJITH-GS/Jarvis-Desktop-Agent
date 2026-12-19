"""
core/session_monitors.py — Background monitors, proactive engine, briefings, and phone dashboard relay.
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime
from typing import Any

from memory.memory_manager import load_memory, pop_last_session, save_session_summary
from core import gemini
from core import platform_hooks


class LiveMonitorsMixin:
    """Background monitoring routines and dashboard synchronization."""

    async def _send_startup_briefing(self) -> None:
        memory = load_memory()
        identity = memory.get("identity", {})

        def _val(k: str) -> str:
            e = identity.get(k, {})
            return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

        lang = _val("language")
        name = _val("name")
        now = datetime.now()
        hour = now.hour
        if hour < 12:
            period = "Good morning"
        elif hour < 17:
            period = "Good afternoon"
        else:
            period = "Good evening"

        def _ordinal_suffix(d: int) -> str:
            if 11 <= (d % 100) <= 13:
                return "th"
            return {1: "st", 2: "nd", 3: "rd"}.get(d % 10, "th")

        time_str = now.strftime("%I:%M %p").lstrip("0")
        day = now.day
        suffix = _ordinal_suffix(day)
        date_str = f"{now.strftime('%A')}, {now.strftime('%B')} {day}{suffix}"
        user_title = name if name else "sir"
        greeting_text = f"{period}, {user_title}! It is {time_str}, {date_str}."

        await asyncio.sleep(0.3)
        if not self.session:
            return

        lang_clause = " Reply in English only."
        name_clause = f" Address the user as {name}." if name else ""

        await asyncio.to_thread(pop_last_session)

        from memory.config_manager import get_startup_actions_config
        startup_cfg = await asyncio.to_thread(get_startup_actions_config)

        # Fetch startup tech, engineering, AI, and regional news
        tech_summary = ""
        try:
            fetch_news = platform_hooks.get_hook("fetch_news_sync") if startup_cfg.get("news", True) else None
            if fetch_news:
                def _is_valid_news(res: object) -> bool:
                    return (
                        isinstance(res, str)
                        and bool(res.strip())
                        and not res.strip().lower().startswith(("no news", "search failed"))
                    )

                raw_tech, raw_regional = await asyncio.gather(
                    asyncio.to_thread(fetch_news, "technology engineering AI news"),
                    asyncio.to_thread(fetch_news, "Madurai Tamil Nadu India news"),
                )

                sections = []
                if _is_valid_news(raw_tech):
                    sections.append(f"=== Tech, Engineering & AI News ===\n{raw_tech.strip()}")
                if _is_valid_news(raw_regional):
                    sections.append(f"=== Regional News (Madurai, Tamil Nadu) ===\n{raw_regional.strip()}")

                if sections:
                    combined_news = "\n\n".join(sections)
                    from plugins.tech_news_display import set_latest_tech_news
                    set_latest_tech_news(combined_news)
                    if getattr(self, "ui", None) is not None and hasattr(self.ui, "show_content"):
                        self.ui.show_content("Tech & Regional News", combined_news)
                    summary_prompt = (
                        "Summarize the following tech, engineering, AI, and regional (Madurai/Tamil Nadu) news "
                        "into ONE very short spoken sentence (under 25 words) highlighting 1 top tech headline and 1 regional headline:\n\n"
                        + combined_news[:4000]
                    )
                    summarized = await asyncio.to_thread(gemini.text, summary_prompt, gemini.FAST)
                    tech_summary = (summarized or combined_news[:300]).strip()
        except Exception as e:
            print(f"[JARVIS] Startup tech news fetch skipped: {e}")

        # Check uncompleted tasks from ProductivityStore
        task_reminder = ""
        if startup_cfg.get("task_reminder", True):
            try:
                from plugins._productivity import ProductivityStore
                store = await asyncio.to_thread(ProductivityStore)
                data = await asyncio.to_thread(store.load)
                tasks = data.get("tasks", {}) if isinstance(data, dict) else {}
                uncompleted = [
                    t for t in tasks.values()
                    if isinstance(t, dict) and t.get("status") not in ("done", "skipped")
                ]
                if uncompleted:
                    n = len(uncompleted)
                    task_reminder = f"Sir, you have {n} uncompleted task{'s' if n != 1 else ''}. "
            except Exception as e:
                print(f"[JARVIS] Startup task check skipped: {e}")

        # Check Classroom assessments and Gmail if enabled
        briefing_summary = ""
        want_sections = []
        if startup_cfg.get("classroom_assessments", True):
            want_sections.append("assessments")
        if startup_cfg.get("check_gmail", True):
            want_sections.append("mail")
        if want_sections:
            try:
                from core.startup.student_briefing import run_student_briefing
                b_report = await run_student_briefing(config={
                    "sections": want_sections,
                    "accounts": startup_cfg.get("gmail_accounts") or [],
                    "timeout_s": 10.0,
                })
                if b_report and b_report.spoken_summary:
                    briefing_summary = b_report.spoken_summary
            except Exception as e:
                print(f"[JARVIS] Startup student briefing skipped: {e}")

        try:
            def _sync_startup_tasks():
                try:
                    from plugins._productivity import get_store, list_tasks
                    list_tasks(get_store(), {"status": "pending"})
                except Exception as e:
                    print(f"[JARVIS] Startup task sync error: {e}")
                try:
                    from actions.reminder import list_reminders
                    list_reminders("upcoming")
                except Exception as e:
                    print(f"[JARVIS] Startup reminder sync error: {e}")
                print("[JARVIS] Startup task & reminder sync complete.")
                if getattr(self, "ui", None):
                    try:
                        from plugins._productivity import get_store
                        tasks_data = get_store().load().get("tasks", {})
                        has_pending = any(t.get("status") == "pending" for t in tasks_data.values())
                        if has_pending and hasattr(self.ui, "show_tasks"):
                            self.ui.show_tasks("pending")
                    except Exception:
                        pass
            asyncio.get_running_loop().run_in_executor(None, _sync_startup_tasks)
        except Exception:
            pass

        if startup_cfg.get("check_gmail", True) and getattr(self, "ui", None):
            try:
                from memory.config_manager import get_google_accounts_metadata

                selected_accounts = [str(a).strip().lower() for a in (startup_cfg.get("gmail_accounts") or [])]
                acct_meta = {str(k).strip().lower(): v for k, v in get_google_accounts_metadata().items()}

                def _show_latest_emails():
                    from core.domain.display import DisplayPayload, EmailItem
                    from gui.email_list import format_emails_plain_text, normalize_email_items, parse_sender

                    email_items: list[EmailItem] = []
                    api_accounts = [
                        a for a in selected_accounts
                        if (acct_meta.get(a, {}).get("access", "apis") != "browser")
                    ]
                    for acct in api_accounts:
                        try:
                            from actions.gmail_tools import gmail_readonly
                            res = gmail_readonly({"action": "list_messages", "max_results": 5, "query": "in:inbox", "account": acct})
                            msgs = (getattr(res, "data", None) or {}).get("messages") or []
                            for m in msgs[:5]:
                                s_name, s_email = parse_sender(str(m.get("from") or ""))
                                email_items.append(
                                    EmailItem(
                                        account=acct,
                                        sender_name=s_name,
                                        sender_email=s_email,
                                        subject=str(m.get("subject") or "(No Subject)"),
                                        snippet=str(m.get("snippet") or ""),
                                        received_at=str(m.get("date") or m.get("internalDate") or ""),
                                        unread=bool(m.get("unread", False)),
                                        thread_id=str(m.get("threadId") or m.get("thread_id") or ""),
                                        message_id=str(m.get("id") or ""),
                                    )
                                )
                            if msgs:
                                print(f"[JARVIS] Startup Gmail API ({acct}) fetched {len(msgs[:5])} emails.")
                        except Exception as e:
                            print(f"[JARVIS] Startup Gmail API ({acct}) error: {e}")

                    browser_accounts = [
                        a for a in selected_accounts
                        if acct_meta.get(a, {}).get("access") == "browser"
                    ]
                    if browser_accounts:
                        try:
                            from plugins.gmail_status import fetch_gmail_status
                            ego_res = fetch_gmail_status("in:inbox")
                            if ego_res and "disabled" not in ego_res.lower():
                                for ln in [x.strip() for x in ego_res.splitlines() if x.strip()][:5]:
                                    email_items.append(
                                        EmailItem(
                                            account=browser_accounts[0],
                                            sender_name="Gmail (Ego)",
                                            subject=ln,
                                        )
                                    )
                        except Exception:
                            pass

                    if email_items:
                        raw_txt = format_emails_plain_text(normalize_email_items(email_items))
                        payload = DisplayPayload(
                            kind="emails",
                            title="Latest Emails",
                            items=email_items,
                            raw=raw_txt,
                        )
                        self.ui.show_content("Latest Emails", raw_txt, payload=payload)

                asyncio.get_running_loop().run_in_executor(None, _show_latest_emails)
            except Exception:
                pass

        if not startup_cfg.get("greeting", True) and not tech_summary and not task_reminder and not briefing_summary:
            return

        ordered_parts: list[str] = []
        for step_key in (startup_cfg.get("order") or ["greeting", "task_reminder", "classroom_assessments", "check_gmail", "news"]):
            if step_key == "greeting" and startup_cfg.get("greeting", True):
                ordered_parts.append(f"Say: '{greeting_text}'")
            elif step_key == "task_reminder" and task_reminder:
                ordered_parts.append(task_reminder)
            elif step_key in ("classroom_assessments", "check_gmail") and briefing_summary:
                ordered_parts.append(briefing_summary)
                briefing_summary = ""  # speak once
            elif step_key == "news" and tech_summary:
                ordered_parts.append(
                    f"Then deliver this brief news headline: {tech_summary} "
                    f"Then briefly ask if they want the full news on screen. "
                    f"If they say yes, call the `show_tech_news_display` tool. "
                    f"If they say no, acknowledge briefly and listen for their next command."
                )

        if ordered_parts:
            prompt = (
                "[STARTUP_BRIEFING] "
                + " ".join(ordered_parts)
                + f" Do not mention the year.{lang_clause}{name_clause}"
            )
        else:
            prompt = (
                f"[STARTUP_BRIEFING] Say exactly: '{greeting_text}' "
                f"{task_reminder}"
                f"Do not mention the year. "
                f"Do not include any motivational speech, talks, inspiration, advice, session recap, or extra commentary. "
                f"Speak little: exactly that short greeting with time, date, and month and stop. Do not call any tools.{lang_clause}{name_clause}"
            )

        if self._turn_done_event:
            self._turn_done_event.clear()

        await self.session.send_client_content(
            turns={"role": "user", "parts": [{"text": prompt}]},
            turn_complete=True,
        )
        self._record_activity()
        print(f"[JARVIS] Startup greeting sent: {greeting_text}")

    async def _save_session_summary(self) -> None:
        log = self._session_log
        if len(log) < 3:
            return
        self._session_log = []

        memory = load_memory()
        lang_entry = memory.get("identity", {}).get("language", {})
        lang = (lang_entry.get("value", "") if isinstance(lang_entry, dict) else str(lang_entry)).strip()
        lang = lang or "English"

        convo = "\n".join(log[-40:])
        prompt = (
            "Summarize this conversation in 1-2 sentences in English. "
            "Focus on what the user accomplished or discussed. "
            "Output ONLY the summary text, nothing else:\n\n" + convo
        )
        try:
            summary = await asyncio.to_thread(
                gemini.text,
                prompt,
                gemini.SMART,
                None,
                30_000,
            )
            if summary:
                save_session_summary(summary, "English")
        except Exception as e:
            print(f"[Memory] ⚠️ Session summary failed: {e}")

    async def _run_system_monitor(self) -> None:
        while True:
            await asyncio.sleep(10)
            if not hasattr(self, "_sys_monitor") or self._sys_monitor is None:
                continue
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert:
                continue

            clean_alert = alert.replace("[SYSTEM_ALERT]", "").strip()

            if hasattr(self.ui, "show_slide_alert"):
                self.ui.show_slide_alert(clean_alert, title="SYSTEM ALERT")

            is_min = getattr(self.ui, "is_jarvis_minimized", lambda: False)()
            is_mut = getattr(self.ui, "muted", False)
            if is_min and is_mut:
                self.ui.muted = False
                self.ui.write_log("SYS: JARVIS unmuted automatically for system alert.")

            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and (time.monotonic() - self._last_user_speech) >= 5:
                self._awake = True
                try:
                    if self.session:
                        msg = (
                            f"{alert}\n\n"
                            "Inform the user immediately and clearly about this system alert in English. "
                            "One brief sentence only."
                        )
                        await self.session.send_client_content(
                            turns={"role": "user", "parts": [{"text": msg}]},
                            turn_complete=True,
                        )
                    else:
                        self.speak(f"System alert: {clean_alert}")
                except Exception as e:
                    _ts = time.strftime("%I:%M:%S %p")
                    print(f"[{_ts}] [Monitor] ⚠️ Could not send alert: {e}")

    async def _run_background_monitor(self) -> None:
        await asyncio.sleep(300)
        while True:
            if self.session and self._awake:
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        chk_fn = platform_hooks.get_hook("monitor_check_all")
                        alerts = await asyncio.to_thread(chk_fn) if chk_fn else []
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                "Inform the user about this development naturally in English. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            print("[JARVIS] Monitor alert sent.")
                            await asyncio.sleep(6)
                    except Exception as e:
                        print(f"[Monitor] ⚠️ Background check error: {e}")
            await asyncio.sleep(1800)

    async def _run_reminder_monitor(self) -> None:
        """Check for due reminders every 5 seconds: show laptop toast notification and speak if JARVIS is running."""
        await asyncio.sleep(3)
        while True:
            try:
                from actions.reminder import check_due_reminders, show_windows_toast

                due = await asyncio.to_thread(check_due_reminders)
                for rem in due:
                    rem_msg = (rem.get("message") or "").strip()
                    if not rem_msg:
                        continue

                    # 1. Always show normal laptop notification & play beep-beep sound
                    asyncio.create_task(asyncio.to_thread(show_windows_toast, "JARVIS Reminder", rem_msg))
                    try:
                        from actions.timers_stopwatch import play_beep_beep
                        asyncio.create_task(asyncio.to_thread(play_beep_beep, 3.0))
                    except Exception:
                        pass

                    # 2. Log to HUD
                    if hasattr(self, "ui") and self.ui:
                        try:
                            self.ui.write_log(f"⏰ Reminder: {rem_msg}")
                            if hasattr(self.ui, "show_slide_alert"):
                                self.ui.show_slide_alert("REMINDER", rem_msg)
                        except Exception:
                            pass

                    # 3. Speak the reminder since JARVIS is turned on
                    try:
                        if getattr(self, "session", None) and getattr(self, "_awake", True):
                            prompt = (
                                f"[REMINDER DUE] {rem_msg}\n"
                                "Remind the user verbally right now in one brief, clear sentence."
                            )
                            await self.session.send_client_content(
                                turns={"role": "user", "parts": [{"text": prompt}]},
                                turn_complete=True,
                            )
                        elif hasattr(self, "speak"):
                            self.speak(f"Reminder: {rem_msg}")
                    except Exception as spk_err:
                        print(f"[ReminderMonitor] Could not speak reminder: {spk_err}")
                        if hasattr(self, "speak"):
                            try:
                                self.speak(f"Reminder: {rem_msg}")
                            except Exception:
                                pass
            except Exception as e:
                print(f"[ReminderMonitor] Check error: {e}")
            await asyncio.sleep(5)

    async def _run_proactive_mode(self) -> None:
        while True:
            await asyncio.sleep(60)
            if not self.session or not self._awake:
                continue

            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue

            if not hasattr(self, "_proactive") or self._proactive is None:
                continue

            if not self._proactive.should_trigger(self._last_user_speech):
                continue

            self._proactive.mark_triggered()

            try:
                memory = await asyncio.to_thread(load_memory)
                lst_fn = platform_hooks.get_hook("list_monitors")
                monitors = await asyncio.to_thread(lst_fn) if lst_fn else []
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory=memory,
                    monitors=monitors or None,
                    recent_turns=recent_turns or None,
                )
                await self.session.send_client_content(
                    turns={"role": "user", "parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                print("[JARVIS] Proactive check-in.")
            except Exception as e:
                print(f"[Proactive] ⚠️ {e}")

    async def _relay_phone_audio(self) -> None:
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                self._phone_active = False
                continue
            self._phone_active = True
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(self._dashboard._command_queue.get(), timeout=0.5)
                if not text:
                    continue
                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    if (hasattr(self, "voice_state") and self.voice_state.is_sleeping) or not self._awake:
                        self.wake(reason="remote command")
                    self._record_activity()
                    await self.session.send_client_content(
                        turns={"role": "user", "parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                else:
                    print(f"[Dashboard] Dropped command (no session): {text}")
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                print(f"[Dashboard] Command error: {e}")
                await asyncio.sleep(0.5)
