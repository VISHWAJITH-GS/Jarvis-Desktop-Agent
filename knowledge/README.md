# JARVIS Desktop Agent — Complete Knowledge Base

Welcome to the **JARVIS (`Mark-LVI`) Knowledge Base**. This directory provides a comprehensive, ground-truth technical reference explaining the architecture, internal mechanisms, data flows, safety invariants, and design trade-offs of every subsystem in JARVIS.

---

## High-Level System Overview

JARVIS is a cross-platform (Windows-first, with macOS and Linux support) real-time voice, vision, and desktop automation AI assistant. Its primary reasoning and bidirectional audio streaming engine is the **Google Gemini Live API**, backed by a **9-rung Gemini model ladder** and an **opt-in local/third-party STT → LLM → TTS pipeline** (`providers/`).

```mermaid
flowchart TB
    User["User (Voice / Hotkey / GUI / Phone Dashboard)"]
    
    subgraph MainThread["Qt Main Thread (ui.py / gui/)"]
        HUD["MainWindow & HudCanvas"]
        Avatar["HoloAvatar (3D Mesh + Visemes)"]
        Overlays["Settings / Permissions / Confirm / Memory Overlays"]
    end

    subgraph AsyncLoop["Background Asyncio Thread (main.py -> core/live_session.py)"]
        Live["JarvisLive Coordinator"]
        Audio["LiveAudioMixin (sounddevice 16kHz/24kHz)"]
        Voice["LiveVoiceMixin (Wake Word / PTT / Sleep)"]
        Monitors["LiveMonitorsMixin (System / News / Reminders)"]
        LocalPipe["PipelineEngine (Optional STT -> LLM -> TTS)"]
    end

    subgraph Workers["Worker Threads & Executors"]
        Dispatch["ToolDispatcher (core/tool_dispatcher.py)"]
        Actions["actions/*.py (OS, UIA, Browser, Files, Vision)"]
        Plugins["plugins/*.py (Focus, English Mode, Gmail, etc.)"]
        BGDispatch["BackgroundWorkflowDispatcher (3-Key Engine)"]
        Agents["AgentRunner & RoutineEngine & Watchers"]
    end

    subgraph SafetyMemory["Safety, Memory & Observability"]
        Perms["ActionExecutionGuard & Permissions"]
        Confirm["ConfirmationManager (Multilingual Gate)"]
        Undo["Shared Undo Stack"]
        Mem["MemoryManager + SQLite FTS5 Store"]
        Tracer["LocalTracer (Redacted JSONL) & TurnTimers"]
    end

    User <--> Audio
    User <--> HUD
    HUD <--> Avatar
    Live <--> Audio
    Live <--> Voice
    Live <--> Monitors
    Live <--> LocalPipe
    Live --> Dispatch
    Dispatch --> Perms --> Confirm
    Confirm --> Actions
    Confirm --> Plugins
    Dispatch --> BGDispatch
    BGDispatch --> Agents
    Actions --> Undo
    Actions --> Mem
    Live --> Tracer
    Dispatch -.->|Thread-safe pyqtSignals / JarvisUI| HUD
```

---

## Knowledge Base Directory Map

| Document | Scope & Covered Subsystems |
|---|---|
| **[01_architecture_and_lifecycle.md](01_architecture_and_lifecycle.md)** | Startup (`main.py`), threading & concurrency boundaries, `core/domain/` contracts, `SessionState` machine, `platform_hooks`, session resumption, and crash recovery. |
| **[02_voice_and_audio_pipeline.md](02_voice_and_audio_pipeline.md)** | Gemini Live audio streaming, `AudioManager`, local wake-word detection (`openwakeword` + `faster-whisper`), Push-to-Talk, `VoiceStateManager`, `EchoGuard`, `speech_filter`, `fast_intent`, `turn_timers`, and `PipelineEngine`. |
| **[03_llm_routing_and_providers.md](03_llm_routing_and_providers.md)** | `core/gemini.py` (`FAST`/`SMART`/`SEARCH`/`LIVE` ladders & cooldowns), `core/engines/`, `core/router.py`, `providers/` (Ollama, OpenAI, Whisper, Piper, ElevenLabs), tool budgeting (`providers/schema.py`), and `prompt_builder.py`. |
| **[04_gui_avatar_and_dashboard.md](04_gui_avatar_and_dashboard.md)** | PyQt6 HUD (`gui/`), `JarvisUI` signal facade, `UIEventBus`, software-rendered `HoloAvatar`, language-free `VisemeStream` lip-sync, and the encrypted HTTPS Phone Dashboard (`dashboard/server.py`). |
| **[05_tools_actions_and_plugins.md](05_tools_actions_and_plugins.md)** | Auto-discovery (`action_loader.py`, `plugin_loader.py`), `ToolDispatcher`, standardized `ActionResult`, built-in actions, hybrid browser automation (`EgoLite` + `CDP`), and plugins (Focus Mode, English Placement Mode, etc.). |
| **[06_agents_workflows_and_learning.md](06_agents_workflows_and_learning.md)** | 3-key `BackgroundWorkflowDispatcher`, declarative TOML agents (`core/agents/`), `RoutineEngine`, event-driven `WatcherManager` (WinRT/UIA/watchdog), and `LearningManager` demonstration-to-skill pipeline + `BenchmarkGate`. |
| **[07_memory_security_and_observability.md](07_memory_security_and_observability.md)** | Two-tier `MemoryManager` + `FTS5MemoryStore` (BM25 + RRF + quarantine), `config_manager.py`, multi-tier `permissions.py`, multilingual `confirm.py`, `undo.py`, `LocalTracer`, and `telemetry_service.py`. |

---

## Core Architectural Rules (Invariants)

1. **Strict Qt Thread Isolation**: Only the Qt main thread (`ui.py` / `gui/`) may create or mutate PyQt6 widgets. Worker threads (`actions/`, `plugins/`, `core/`) communicate with the UI exclusively through thread-safe methods on `player` (`JarvisUI`), which emit `pyqtSignal`s, or via `ui/event_bus.py`.
2. **One-Directional Layering (`ARCHITECTURE_V2.md`)**: `UI -> Runtime -> Services -> Adapters -> Domain`. `core/domain/` is pure Python (stdlib-only) with zero Qt, network, or OS dependencies.
3. **Never Assume Success**: Computer-driving tools verify outcomes (checking process tables, reading back volume/settings, verifying chat recipients) and return a typed `ActionResult` (`done`, `unverified`, `failed`, `needs_confirmation`, `started`, `blocked`, `unsupported`, `pending`).
4. **User-Only Confirmation**: Destructive or sensitive actions cannot be confirmed by the AI model. `core/confirm.py` parks a `PendingAction` and intercepts user speech/clicks in code before the model sees them.
5. **Zero-Cost Optional Features**: Features like local wake-word detection (`openwakeword`/`faster-whisper`) and alternative `providers/` are lazy-imported only when enabled, keeping startup fast and baseline overhead minimal.
