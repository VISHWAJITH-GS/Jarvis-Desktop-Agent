# 04 — PyQt6 HUD, Holographic Avatar, Lip-Sync, and Web Dashboard

This document explains how JARVIS renders its desktop HUD, enforces Qt thread safety, animates the software-rendered 3D avatar with language-free lip-sync, and serves the encrypted mobile web dashboard.

---

## 1. PyQt6 HUD & Thread-Safe Facade (`ui.py`, `gui/`)

`ui.py` is a thin compatibility facade re-exporting `gui/__init__.py`. The GUI is decomposed into focused modules:

| Module | Responsibility |
|---|---|
| `gui/facade.py` | `JarvisUI` — thread-safe public API (`write_log`, `show_content`, `show_quiz`, `show_review`, `show_video`, `set_state`, `sync_mute_state`, `show_screen_glow`, `show_slide_alert`, `show_task_progress`, `notch_set_state`, `notch_alert`, `notch_set_transcript`) and DPI auto-scaling (`_auto_ui_scale`, `_apply_ui_scale`). |
| `gui/window.py`, `gui/window_*.py` | `MainWindow` — frameless resizable window, media playback (`QMediaPlayer` / `QGraphicsVideoItem`), audio controls, panel management, and `pyqtSignal` slots. |
| `gui/notch.py` | `NotchWidget` — top-center macOS Notch / Dynamic Island minimized mode (`mini_style`: `notch`, `island`, `orb` fallback), lazy-imported when `mini_style != "orb"`. |
| `gui/hud.py` | `HudCanvas` and `HudConversationWidget` (streaming user/assistant transcript with top/bottom gradient fade `HudFadeOverlay`). |
| `gui/docks.py` | `BottomChatDock`, `LeftSearchDock`, `MinimizedDisplaysDock`, `MinimizedDisplayPill`. |
| `gui/overlays.py`, `gui/settings_overlays.py`, `gui/providers_panel.py` | `SetupOverlay`, `CustomizeOverlay` (HueWheel accent retinting), `PluginManagerOverlay`, `PermissionsDrawerOverlay`, `MemoryOverlay`, `AudioDeviceOverlay`, `ProvidersOverlay`, `ConfirmBanner`, `RemoteKeyOverlay`. |
| `gui/display_windows.py`, `gui/telemetry_*.py` | Floating/dockable display windows (`RemindersDisplayWindow`, `MemoryActionsDisplayWindow`, `TasksDisplayWindow`, `TodoListDisplayWindow`, `TelemetryDisplayWindow`, `MasterTelemetryPanel`). |
| `gui/theme.py` | `C` color palette, dynamic accent retinting (`apply_ui_accent`, `retheme_all_widgets`), `Montserrat` / `keena_font`. |
| `ui/event_bus.py` | `UIEventBus` — thread-safe pub-sub bus (`log`, `alert`, `content`) decoupling worker threads from Qt. |

### The Qt Threading Rule
- **All widgets are created and mutated exclusively on the Qt main thread.**
- Worker threads call methods on `player` (`JarvisUI`), which only emit `pyqtSignal`s on `MainWindow` (e.g., `show_content` → `_content_sig` → `_show_content` slot).
- `JarvisUI` also exposes `_RootShim` (`mainloop()` calling `QApplication.exec()`) for lifecycle compatibility.

### Minimized Notch / Dynamic Island Mode (`gui/notch.py`, `mini_style`)
- Configured via `mini_style` in `config/api_keys.json` (`notch` default, `island`, or `orb` legacy 58×58 bottom-left reactor fallback; mtime-cached hot-reload in `memory/config_manager.py`, selectable in `CustomizeOverlay` and Settings tab without restart).
- **Three levels**:
  1. **Collapsed** (~180×30 px, top-center of `MainWindow`'s monitor): `QPainterPath` pill with state-tinted glass gradient/border (`LISTENING` accent, `SPEAKING` gold, `THINKING` light blue, `SLEEPING` dim indigo, `MUTED` gray, `ERROR` red), audio-reactive concentric radar dot, and multi-band volume frequency radar bars (reacting to mic levels and viseme energy/openness/formant/tilt; live `C` palette retinting). `HudCanvas` paint timer is paused while collapsed.
  2. **Peek (hover)** (~380×110 px, `QVariantAnimation` + `QEasingCurve.OutBack`, 400 ms leave debounce): state label, last transcript line, and no-focus buttons (`MIC`/`MUTED`, `EXPAND`/`COLLAPSE`, `STOP`, `HUD`). Clicking `EXPAND` expands the notch to host the full **JARVIS Intelligence Matrix** (`MainWindow._drawer` with all 6 tabs: `CHAT LOG`, `TELEMETRY`, `AUDIO CORE`, `SETTINGS`, `TASKS`, `AGENTS`).
  3. **Full HUD (click)**: hides the notch, resumes the HUD paint timer, and restores `MainWindow` to its previous geometry.
- **Proactive expansion**: auto-expands for `ContactWatcher` alerts and `show_task_progress` / `WAITING_APPROVAL` (~4 s auto-collapse) and for pending confirmations (`PendingAction` CONFIRM / CANCEL + 60 s countdown, staying expanded until resolved or expired via the same user-only `ConfirmationManager.resolve_by_button` path as `ConfirmBanner`).
- **Desktop safety**: `WA_ShowWithoutActivating` + Windows `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` (never steals focus), `WDA_EXCLUDEFROMCAPTURE` (absent from screen captures), and hides automatically when `SHQueryUserNotificationState` reports a fullscreen app/game.

---

## 2. Holographic 3D Avatar (`core/avatar.py`, `core/avatar_mesh.py`)

Instead of a static image or OpenGL dependency, JARVIS renders a **3D holographic human head** in pure software (`QPainter`):

- **Anatomy (`core/avatar_mesh.py`)**: Built around MediaPipe's canonical face model (`core/face_model.obj`) with real eyelids, nostrils, lips, cheekbones, and `JAW_PIVOT` / `JAW_MAX`.
- **Software Rendering (`core/avatar.py`)**:
  - Perspective camera (`_CAM_D = 4.6`), batched wireframe opacity buckets (`_BUCKETS = 4`), and a 192-step surface-shading color LUT (`_LUT_N = 192`).
  - Theme-agnostic: `paint()` accepts palette colors, so the UI HueWheel retints the entire 3D head live.
- **Facial Acting & Gaze**:
  - **Face as Status**: Meets your eyes while `LISTENING`, looks away while `THINKING`, drops eyelids while `SLEEPING`, glances down when new content appears.
  - **Natural Motion**: Gaze saccades between fixations, natural blinking, brow lifts (`_BROW_LIFT = 0.14`) tracking phrase stress, and subtle head nods.
- **Frame-Rate Independent Mouth Timing**:
  - Uses exponential time constants (`_rate(dt, tau) = 1 - exp(-dt / tau)`) so mouth speed is identical at 20, 30, or 60 FPS:
    - `_TAU_OPEN = 0.022s` (jaw opening on vowels)
    - `_TAU_SHUT = 0.012s` (fast lip closure on `/m/, /b/, /p/` within a 20 ms frame)
    - `_TAU_REST = 0.055s` (settling after speech)

---

## 3. Language-Free Lip-Sync (`core/viseme.py`)

Audio formants alone cannot distinguish `/m/` from `/n/` (both are nasal, but `/m/` presses the lips shut). `VisemeStream` fuses **text** + **audio**:

1. **13 Viseme Shapes (`VISEMES`)**: `(openness, width, closure)` for `REST`, `AA`, `E`, `I`, `O`, `U`, `MBP` (closure=1.0), `FV` (closure=0.55), `S`, `L`, `TD`, `K`, `R`.
2. **Unicode Reduction (Language-Independent)**:
   - Strips diacritics via Unicode decomposition (`é→e`, `ü→u`, `ł→l`), maps undecomposed Latin (`ß→s`, `ø→o`), and transliterates Cyrillic and Greek into the 26 base Latin letters.
   - Scripts whose spelling does not encode pronunciation (CJK, Arabic, Devanagari, Hebrew, Thai) are detected by coverage and fall back cleanly to audio-only formant shapes (`_pcm_visemes`).
3. **Playback-Cursor Scheduling**:
   - In `core/session_audio.py`, viseme frames (`_VIS_HOP = 480` samples = 20 ms = 50 shapes/sec) are scheduled against `self._play_cursor` (actual speaker playback wall-clock time) rather than buffer-write time, keeping lips synchronized with audible sound.

---

## 4. Encrypted HTTPS Phone Dashboard (`dashboard/server.py`)

`dashboard/server.py` provides a mobile/remote web interface (`dashboard/static/app.html`, `login.html`):

- **Dual-Port TLS Enforcement**:
  - Port `8000` (HTTP) exists solely to redirect browsers to `SECURE_PORT = 8001` (HTTPS with auto-generated self-signed certificate).
  - The pairing QR code encodes `https://<host>:8001` directly. The server refuses to start without TLS.
- **Zero-Trust Command Encryption**:
  - An 8-character pairing key (from a 31-character unambiguous alphabet excluding `O/I/L/0/1`) is displayed on the HUD (`RemoteKeyOverlay`).
  - Both client (`crypto-js.min.js`) and server derive an AES-256 key using **PBKDF2** (`_AES_SALT = b"JARVIS-DASHBOARD-v1"`).
  - Commands and sensitive payloads are encrypted with **AES-256-GCM** inside the TLS tunnel.
- **Capabilities**:
  - **Phone Mic Relay**: Streams mobile microphone audio over WebSocket to `JarvisLive._relay_phone_audio()`, pausing the PC mic (`self._phone_active = True`) while active.
  - **Text Commands & Status**: Real-time WebSocket status broadcasts (`active`, `sleeping`) and command dispatch.
  - **File Uploads**: Accepts uploads up to `MAX_UPLOAD_MB = 500` into `~/Downloads/JARVIS Uploads` (or fallback).
