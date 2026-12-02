# 06 — Background Workflows, Declarative Agents, Routines, Watchers, and Skill Learning

This document explains how JARVIS executes multi-step tasks asynchronously, runs declarative TOML agents, schedules routines, watches OS/IDE events, and learns new skills from user demonstrations.

---

## 1. 3-Key Non-Blocking Background Workflow Dispatcher (`core/dispatcher.py`)

To prevent multi-step tasks from blocking the voice conversation or exhausting the main quota, `BackgroundWorkflowDispatcher` uses **3 isolated Gemini API key/client pools**:

- `GEMINI_KEY_MAIN`: Dedicated to the live conversational dispatcher (voice/text turns, single-step queries, task decomposition).
- `GEMINI_KEY_WORKER_1`: Dedicated quota pool for Background Worker-1.
- `GEMINI_KEY_WORKER_2`: Dedicated quota pool for Background Worker-2.

### Execution Mechanics
- **<300ms Return Guarantee**: `dispatch_background_workflow(goal, steps)` pushes a `WorkflowTask` into an `asyncio.Queue` and returns immediately.
- **2-Worker Concurrency Cap**: Maximum 2 concurrent multi-step workers (`Worker-1`, `Worker-2`); extra tasks queue cleanly.
- **State Machine**: `QUEUED` → `RUNNING` → (`WAITING_APPROVAL`) → `DONE` / `FAILED` / `CANCELLED`.
- **Context Propagation & Retries**: Step $N$ output is injected into `accumulated_context` for Step $N+1$; each `WorkflowStep` has `retries_left = 2` for transient errors.
- **Human-in-the-Loop Approval Gate**: Steps matching `SENSITIVE_ACTIONS` (`send_email`, `whatsapp_send`, `delete_file`, `git_push`, `shutdown`, etc.) pause in `WAITING_APPROVAL`, emit a spoken confirmation prompt via the Main Key, and resume only when `resolve_worker_approval(task_id, approved)` is called.

---

## 2. Declarative TOML Agents (`core/agents/`, `agents/specs/*.toml`)

JARVIS supports standalone declarative agents defined as TOML specs in `agents/specs/` (e.g., `daily_review.toml`, `email_triage.toml`, `github_pusher.toml`, `morning_brief.toml`, `study_helper.toml`, `system_watch.toml`):

- **`core/agents/spec.py`**: Parses and validates `AgentSpec` fields, names, and tool allowlists.
- **`core/agents/manager.py` (`AgentManager`)**: Handles CRUD, safe TOML import/export (rejects symlinks, path traversal, `.env`/`api_keys.json`/`.pem`/`.key`), and LLM-drafted spec validation.
- **`core/agents/runner.py` & `chat_router.py`**: Executes agent specs within their declared tool/risk constraints.
- **`core/agents/state_store.py`**: Persists agent state and run logs in SQLite (`memory/agent_states.db`).

---

## 3. Consolidated Routine Engine (`core/routines/`)

`RoutineEngine` (`core/routines/engine.py`) unifies scheduled automations and reminders (`memory/routines.db`):
- **Triggers**: `once`, `daily`, `weekly`, `monthly`, every $N$ minutes, `at_startup` (runs immediately on engine boot), and `after_idle` (fires when user inactivity exceeds threshold).
- **Actions**:
  - `speak`: Subject to `quiet_hours.py` suppression unless `is_exact_time=True`.
  - `tool`: Invokes a registered `ActionRegistry` tool.
  - `task`: Launches a background task.
- **Legacy Migration (`migration.py`)**: Automatically migrates legacy reminders (`memory/reminders/`) into `RoutineStore` on first run.

---

## 4. Event-Driven Background Watchers (`core/watchers.py`)

`WatcherManager` coordinates two real-time proactive watchers:

1. **Contact Message Watcher (`ContactWatcher`)**:
   - **Primary**: Subscribes to Windows Runtime toast notifications (`WinRT UserNotificationListener`, `NotificationKinds.TOAST`).
   - **Fallbacks**: Polls Windows Notification SQLite DB (`wpndatabase.db`) and Windows UIA Action Center.
   - **Matching**: Case-insensitive fuzzy matching (`rapidfuzz` with `difflib` fallback) against `WatchedContactRule` (`contact_name`, `app_filter` e.g. `["whatsapp", "edge"]`, `one_shot=True`).
   - **Alerting**: Injects a high-priority proactive voice alert into the active Gemini Live session and updates HUD badges.
2. **Google Antigravity Task Watcher (`AntigravityWatcher`)**:
   - **Dual-Signal Monitoring**:
     - Filesystem `watchdog.observers.Observer` watching `~/.gemini/antigravity-cli/`, `~/.gemini/antigravity/`, and workspace `.gemini` logs for `COMPLETED`, `FAILED`, and `WAITING_FOR_APPROVAL` transitions.
     - Window title & `uiautomation` inspection for approval prompts (`"Request Review"`, `"Walkthrough"`, `"Approve"`, `"Run command"`).

---

## 5. Skill Learning by Demonstration (`core/skill_learning/`) & Benchmark Gate

`LearningManager` (`core/skill_learning/learning_manager.py`) enables JARVIS to learn reusable skills from user demonstrations:

1. **Observation (`ObservationEngine`)**: Records UI events and user actions while `is_learning_active()` is `True` (during which `ToolDispatcher` blocks autonomous tool execution so JARVIS stays purely observant).
2. **Abstraction (`SkillGenerator`)**: Uses Gemini (with `CooldownQueue` quota handling) to synthesize recorded events into a declarative `SkillDefinition`.
3. **Validation (`SkillValidator`)**: Validates generated workflows and parameter schemas against `ActionRegistry`.
4. **Storage & Registry (`skill_storage.py`, `skill_registry.py`)**: Stores skills in `skills/` (with versioned backups in `skills/.backups/`) and deduplicates near-duplicates.
5. **Approval & Benchmark Gate (`services/tracing/benchmark_gate.py`)**:
   - Enforces user approval before autonomous activation.
   - `BenchmarkGate` runs a **5-run replay** requiring **no pass-rate drop** and **p95 latency <= +10%** before activating learned patterns.
6. **Execution (`SkillExecutor`)**: Executes approved skills deterministically.
