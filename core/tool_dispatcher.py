"""
core/tool_dispatcher.py — Tool execution engine and dispatch pipeline.
"""

from __future__ import annotations

import asyncio
import time
import traceback
from pathlib import Path
from typing import Any

from google.genai import types
from memory.memory_manager import update_memory, search_memory
from core import undo as undo_stack
from core import confirm as confirm_gate
from core import outcome
from core import platform_hooks


_TOOL_TRACER = None


def _get_tool_tracer():
    global _TOOL_TRACER
    if _TOOL_TRACER is None:
        from services.tracing.tracer import LocalTracer

        base_dir = Path(__file__).resolve().parent.parent
        _TOOL_TRACER = LocalTracer(base_dir / "logs" / "turn_traces.jsonl")
    return _TOOL_TRACER


class ToolDispatcher:
    """Dispatches tool calls during a live voice/assistant turn."""

    def __init__(self, session_context: Any = None):
        self.ctx = session_context

    async def execute_tool(self, live: Any, fc: Any) -> types.FunctionResponse:
        live._record_activity()
        if hasattr(live, "voice_state"):
            live.voice_state.begin_command()
        try:
            return await self.execute_tool_inner(live, fc)
        except asyncio.CancelledError:
            if fc.name in ("computer_control", "computer_use", "takeover_desktop", "windows_uia"):
                platform_hooks.call_hook("cancel_pointer")
            raise
        finally:
            if hasattr(live, "voice_state"):
                live.voice_state.end_command()
            live._record_activity()

    async def execute_tool_inner(self, live: Any, fc: Any) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        _ts_now = time.strftime("%I:%M:%S %p")
        desktop = name in ("computer_control", "computer_use", "windows_uia", "screen_process", "takeover_desktop")
        log_args = "[desktop]" if desktop else str(args)[:50]
        print(f"[{_ts_now}] [JARVIS] 🔧 {name}  {log_args}")
        _t_tool = time.monotonic()
        if live.ui:
            live.ui.set_state("THINKING")

        try:
            from core.telemetry_service import get_event_bus
            get_event_bus().emit_event("TOOL", f"{name} · running", level="info")
            get_event_bus().emit_status_pill(agent_state="ACTING")
        except Exception:
            pass

        def _restore_listening():
            try:
                if (
                    hasattr(live, "voice_state")
                    and not live.voice_state.is_disabled
                    and not live.voice_state.is_sleeping
                ):
                    if not live.voice_state.is_speaking:
                        live.voice_state.return_to_listening()
                elif (
                    live.ui
                    and not live.ui.muted
                    and not (
                        hasattr(live, "voice_state") and (live.voice_state.is_disabled or live.voice_state.is_sleeping)
                    )
                ):
                    live.ui.set_state("LISTENING")
            except Exception:
                pass

        # Deterministic activation gate (defense-in-depth)
        _gate = getattr(live, "_activation_gate", None)
        if _gate is not None and not _gate.is_authorized:
            msg = f"Action '{name}' blocked: utterance did not start with Jarvis."
            print(f"[ActivationGate] BLOCKED tool '{name}' in ToolDispatcher")
            _restore_listening()
            return types.FunctionResponse(
                id=fc.id,
                name=name,
                response={"result": msg, "status": "blocked", "silent": True},
            )

        # Central permission policy gate + RBAC CapabilityPolicy check
        try:
            from core.permissions import resolve_action_policy, POLICY_DENY, POLICY_ALLOW, log_permission_decision
            from core.capability_policy import get_default_capability_policy, required_capabilities_for_tool

            pol, p_entry = resolve_action_policy(name, args)
            p_id = p_entry.id if p_entry else f"tool:{name}"
            if pol == POLICY_DENY:
                msg = f"Action '{name}' is denied by permission settings."
                log_permission_decision(p_id, name, "DENIED", msg)
                _restore_listening()
                return types.FunctionResponse(
                    id=fc.id,
                    name=name,
                    response={"result": msg, "status": "blocked"},
                )

            cap_policy = get_default_capability_policy()
            caller_id = str(getattr(live, "agent_id", "") or "_default")
            for req_cap in required_capabilities_for_tool(name):
                cap_str = req_cap.value if hasattr(req_cap, "value") else str(req_cap)
                if not cap_policy.check(caller_id, cap_str, name):
                    msg = f"Action '{name}' blocked: missing capability '{cap_str}'."
                    log_permission_decision(p_id, name, "DENIED", msg)
                    _restore_listening()
                    return types.FunctionResponse(
                        id=fc.id,
                        name=name,
                        response={"result": msg, "status": "blocked"},
                    )
        except Exception as pe:
            print(f"[Permissions] Central check exception: {pe}")

        if name == "save_memory":
            category = args.get("category", "notes")
            key = args.get("key", "")
            value = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                print(f"[Memory] 💾 save_memory: {category}/{key} = {value}")
            if (
                live.ui
                and not live.ui.muted
                and not (
                    hasattr(live, "voice_state") and (live.voice_state.is_disabled or live.voice_state.is_sleeping)
                )
            ):
                live.ui.set_state("LISTENING")
            return types.FunctionResponse(id=fc.id, name=name, response={"result": "ok", "silent": True})

        loop = asyncio.get_event_loop()
        result = "Done."

        try:
            if name == "recall_memory":
                result = search_memory(args.get("query", ""), limit=8)

            elif name == "undo":
                if str(args.get("action", "")).lower().strip() == "list":
                    items = undo_stack.history()
                    result = (
                        (
                            "Things I can undo, most recent first:\n"
                            + "\n".join(f"{i + 1}. {t}" for i, t in enumerate(items))
                        )
                        if items
                        else "I have not changed anything I can undo yet."
                    )
                else:
                    result = await loop.run_in_executor(None, undo_stack.undo_last)

            elif name == "screen_process":
                _now = time.monotonic()
                _cooldown = 4.0
                if live._vision_busy or (_now - live._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - live._vision_last_time))
                    print(f"[Vision] ⏳ Cooldown active ({_wait:.1f}s remaining) — ignoring duplicate call")
                    result = "Vision is still processing the previous request. I will not call this again."
                else:
                    live._vision_busy = True
                    live._vision_last_time = _now
                    user_text = args.get("text", "What do you see on my screen?")
                    if live.ui and hasattr(live.ui, "show_screen_glow"):
                        live.ui.show_screen_glow(2500)

                    cap_fn = platform_hooks.get_hook("capture_screen_frame") or platform_hooks.get_hook("capture_screen")
                    try:
                        if not cap_fn:
                            raise RuntimeError("Screen capture unavailable")
                        img_b, mime_t, *metadata = await loop.run_in_executor(None, cap_fn)
                        if metadata:
                            import json
                            user_text += "\nImage pixels require this frame_id. Frame " + json.dumps(metadata[0])
                    except Exception:
                        live._vision_busy = False
                        raise
                    print(f"[Vision] 🖥️  Screen: {len(img_b):,} bytes")
                    live._pending_vision = (img_b, mime_t, user_text, "screen")
                    result = (
                        "[VISION_ACTIVE] Screen captured and attached to this "
                        "same exchange. Do not acknowledge and do not answer yet — the image "
                        "is arriving with this result. Reply once, from what you actually see "
                        "in it."
                    )

            elif name == "system_status":
                status_fn = platform_hooks.get_hook("get_system_status")
                if status_fn:
                    r = await loop.run_in_executor(None, status_fn)
                    result = str(r)
                else:
                    result = "System status hook unavailable."

            elif name == "dispatch_background_workflow":
                from core.dispatcher import BackgroundWorkflowDispatcher
                dispatcher = BackgroundWorkflowDispatcher.get_instance(player=live.ui, live_session=live)
                if getattr(live, "_loop", None):
                    dispatcher.start(loop=live._loop)
                goal = str(args.get("goal") or "").strip()
                steps = args.get("steps") or []
                res = dispatcher.dispatch_background_workflow(goal=goal, steps=steps)
                import json
                result = json.dumps(res)

            elif name == "get_worker_status":
                from core.dispatcher import BackgroundWorkflowDispatcher
                dispatcher = BackgroundWorkflowDispatcher.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(dispatcher.get_worker_status())

            elif name == "cancel_background_task":
                from core.dispatcher import BackgroundWorkflowDispatcher
                dispatcher = BackgroundWorkflowDispatcher.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(dispatcher.cancel_background_task(task_id=str(args.get("task_id") or "")))

            elif name == "resolve_worker_approval":
                from core.dispatcher import BackgroundWorkflowDispatcher
                dispatcher = BackgroundWorkflowDispatcher.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(dispatcher.resolve_worker_approval(
                    task_id=str(args.get("task_id") or ""),
                    approved=bool(args.get("approved", True)),
                ))

            elif name == "watch_contact_messages":
                from core.watchers import WatcherManager
                ws = WatcherManager.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(ws.watch_contact_messages(
                    contact_name=str(args.get("contact_name") or args.get("contact") or ""),
                    app_filter=args.get("app_filter"),
                    one_shot=bool(args.get("one_shot", True)),
                ))

            elif name == "stop_watching_contact":
                from core.watchers import WatcherManager
                ws = WatcherManager.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(ws.stop_watching_contact(
                    contact_name=str(args.get("contact_name") or args.get("contact") or ""),
                ))

            elif name == "watch_antigravity_task":
                from core.watchers import WatcherManager
                ws = WatcherManager.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(ws.watch_antigravity_task(
                    workspace_hint=str(args.get("workspace_hint") or ""),
                ))

            elif name == "stop_watching_antigravity":
                from core.watchers import WatcherManager
                ws = WatcherManager.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(ws.stop_watching_antigravity())

            elif name == "enable_gesture_mode":
                from actions.gesture_control import GestureControlService
                svc = GestureControlService.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(svc.enable())

            elif name == "disable_gesture_mode":
                from actions.gesture_control import GestureControlService
                svc = GestureControlService.get_instance(player=live.ui, live_session=live)
                import json
                result = json.dumps(svc.disable())

            elif name == "enable_mouse_control":
                from actions.gesture_control import enable_mouse_control
                result = enable_mouse_control(player=live.ui, live_session=live)

            elif name == "disable_mouse_control":
                from actions.gesture_control import disable_mouse_control
                result = disable_mouse_control(player=live.ui, live_session=live)

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic = args.get("topic", "").strip()
                if action == "add" and topic:
                    add_fn = platform_hooks.get_hook("add_monitor")
                    result = await asyncio.to_thread(add_fn, topic) if add_fn else "Add monitor unavailable."
                elif action == "remove" and topic:
                    rem_fn = platform_hooks.get_hook("remove_monitor")
                    result = await asyncio.to_thread(rem_fn, topic) if rem_fn else "Remove monitor unavailable."
                elif action == "list":
                    lst_fn = platform_hooks.get_hook("list_monitors")
                    topics = await asyncio.to_thread(lst_fn) if lst_fn else []
                    result = ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
                else:
                    result = "Specify action (add/remove/list) and a topic."

            elif name == "sleep_jarvis":
                if not live._wake_enabled:
                    live._wake_enabled = True
                    from memory.config_manager import save_wake_word_enabled

                    save_wake_word_enabled(True)
                live.sleep(reason="voice command")
                result = f"Going to sleep. Say {live._wake_words_label()} or press Ctrl+Alt+K whenever you need me."

            elif name == "shutdown_jarvis":

                def _run_confirmed_shutdown() -> str:
                    if live.ui:
                        live.ui.write_log("SYS: Shutdown confirmed — closing JARVIS.")

                    async def _do_shutdown():
                        await live._save_session_summary()
                        if live.session:
                            try:
                                await live.session.send_client_content(
                                    turns={
                                        "role": "user",
                                        "parts": [{"text": "Say a brief natural goodbye to the user."}],
                                    },
                                    turn_complete=True,
                                )
                            except Exception:
                                pass
                        await asyncio.sleep(1.5)
                        live.shutdown_listeners()
                        import os as _os

                        _os._exit(0)

                    if live._loop and not live._loop.is_closed():
                        asyncio.run_coroutine_threadsafe(_do_shutdown(), live._loop)
                    else:
                        live.shutdown_listeners()
                        import os as _os

                        _os._exit(0)
                    return "Shutting down JARVIS."

                result = confirm_gate.request_action(
                    action="shutdown_jarvis",
                    parameters={},
                    risk_level="high_impact",
                    title="Shut Down JARVIS",
                    detail="Completely close and exit the JARVIS voice assistant.",
                    run=_run_confirmed_shutdown,
                )

            elif name in ("whatsapp_send", "send_message") and confirm_gate.has_recent_execution(name, params=args, seconds=60.0):
                result = "Message has already been sent."
            elif live._action_registry and live._action_registry.has(name):
                if name == "file_processor" and not args.get("file_path") and live.ui and live.ui.current_file:
                    args["file_path"] = live.ui.current_file
                if (
                    name == "dev_agent"
                    and not args.get("folder")
                    and live.ui
                    and live.ui.current_file
                    and Path(live.ui.current_file).is_dir()
                    and str(args.get("mode") or "").lower() != "status"
                ):
                    args["folder"] = live.ui.current_file
                    args["mode"] = "improve"
                _ctx = {"player": live.ui, "speak": live.speak, "response": None, "session_memory": None}
                live._ensure_executor()
                try:
                    r = await loop.run_in_executor(None, lambda: live._action_registry.run(name, args, _ctx))
                except RuntimeError as re_err:
                    if "shutdown" in str(re_err).lower():
                        live._ensure_executor()
                        r = await loop.run_in_executor(None, lambda: live._action_registry.run(name, args, _ctx))
                    else:
                        raise
                result = r or "Done."
                if name == "web_search" and r and not r.startswith("No results") and not r.startswith("Search failed"):
                    _mode = args.get("mode", "search")
                    _query = args.get("query") or ", ".join(args.get("items", []))
                    _label = f"{_mode.upper()} — {_query[:38]}" if _query else _mode.upper()
                    if live.ui:
                        live.ui.show_content(_label, outcome.unwrap(r))

            else:
                if live._plugin_registry and live._plugin_registry.has(name):
                    live._ensure_executor()
                    try:
                        r = await loop.run_in_executor(
                            None, lambda: live._plugin_registry.run(name, args, player=live.ui, session_memory=None)
                        )
                    except RuntimeError as re_err:
                        if "shutdown" in str(re_err).lower():
                            live._ensure_executor()
                            r = await loop.run_in_executor(
                                None, lambda: live._plugin_registry.run(name, args, player=live.ui, session_memory=None)
                            )
                        else:
                            raise
                    result = r or "Done."
                else:
                    result = f"Unknown tool: {name}"

            # Automatic visual outcome verification for side-effect actions
            try:
                import importlib
                visual_verifier = importlib.import_module("actions.visual_verifier")
                if visual_verifier.should_auto_verify(name, args):
                    verif = await loop.run_in_executor(
                        None, lambda: visual_verifier.auto_verify_action(name, args, result, player=live.ui)
                    )
                    if verif:
                        v_data = verif.data or {}
                        v_verdict = v_data.get("verdict", "unverifiable")
                        v_vocab = v_data.get("status_vocabulary", "unverified")
                        result = f"{result}\n[VERIFICATION: {v_vocab.upper()} - {v_verdict.upper()}] {verif.message}"
            except Exception as verif_err:
                print(f"[Verifier] ⚠️ Auto-verify hook error: {verif_err}")

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            try:
                live.speak_error(name, e)
            except Exception:
                pass
            try:
                from core.telemetry_service import get_event_bus
                _dur_ms = (time.monotonic() - _t_tool) * 1000
                get_event_bus().emit_event("FAULT", f"tool {name} · failed", level="error")
                get_event_bus().emit_action(label=f"{name}: {log_args}", category="TO", duration_ms=_dur_ms, success=False)
                get_event_bus().emit_error(f"Tool '{name}' failed: {e}")
            except Exception:
                pass

        _dur_ms = (time.monotonic() - _t_tool) * 1000
        _failed = str(result).startswith((f"Tool '{name}' failed", "status=failed", "status=unverified", "status=blocked"))
        if not _failed:
            try:
                from core.telemetry_service import get_event_bus
                get_event_bus().emit_event("TOOL", f"{name} ok · {int(_dur_ms)}ms", level="success")
                _cat = "TO"
                if any(k in name for k in ("time", "timer", "alarm", "reminder")):
                    _cat = "TI"
                elif any(k in name for k in ("memory", "notes")):
                    _cat = "ME"
                elif any(k in name for k in ("system", "brightness", "volume")):
                    _cat = "SY"
                get_event_bus().emit_action(label=f"{name}: {log_args}", category=_cat, duration_ms=_dur_ms, success=True)
            except Exception:
                pass
        try:
            from services.tracing.tracer import TurnTrace

            _get_tool_tracer().record(
                TurnTrace(
                    turn_id=str(getattr(fc, "id", "") or f"tool-{int(time.time() * 1000)}"),
                    engine="live_tool",
                    model_rung=str(getattr(live, "live_model", "") or ""),
                    latency_ms=round(_dur_ms, 2),
                    payload_chars=len(str(result or "")),
                    tool_calls=[
                        {
                            "tool": name,
                            "status": "error" if _failed else "ok",
                            "latency_ms": round(_dur_ms, 2),
                        }
                    ],
                )
            )
        except Exception:
            pass

        # Pre-cloud secret redaction (OpenUltron safety guard)
        try:
            from core.safety_redact import redact as _redact_output

            if isinstance(result, str):
                result = _redact_output(result)
            elif result is not None:
                result = _redact_output(str(result))
        except Exception:
            pass

        _restore_listening()

        _ts_done = time.strftime("%I:%M:%S %p")
        print(f"[{_ts_done}] [JARVIS] 📤 {name} ({(time.monotonic() - _t_tool) * 1000:.0f} ms) → {'[desktop]' if desktop else str(result)[:80]}")
        if "[CONFIRMATION_PENDING]" in str(result) and getattr(live, "ui", None):
            try:
                _clean_conf = str(result).replace("[CONFIRMATION_PENDING]", "").strip()
                live.ui.write_log(f"CONFIRM? {_clean_conf}")
            except Exception:
                pass

        _sched = None
        if live._action_registry:
            _sched = live._action_registry.scheduling(name)
        if not _sched and live._plugin_registry:
            _sched = live._plugin_registry.scheduling(name)
        _extra = {"scheduling": _sched} if _sched else {}
        return types.FunctionResponse(id=fc.id, name=name, response={"result": result}, **_extra)
