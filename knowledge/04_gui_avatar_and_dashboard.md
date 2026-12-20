# 04 — PyQt6 HUD, Holographic Avatar, Lip-Sync, and Web Dashboard

This document explains how JARVIS renders its desktop HUD, enforces Qt thread safety, animates the software-rendered 3D avatar with language-free lip-sync, and serves the encrypted mobile web dashboard.

---

## 1. PyQt6 HUD & Thread-Safe Facade (`ui.py`, `gui/`)

`ui.py` is a thin compatibility facade re-exporting `gui/__init__.py`. The GUI is decomposed into focused modules:

| Module | Responsibility |
|---|---|
| `gui/facade.py` | `JarvisUI` — thread-safe public API (`write_log`, `show_content`, `show_quiz`, `show_review`, `show_video`, `set_state`, `sync_mute_state`, `show_screen_glow`, `show_slide_alert`, `show_task_progress`, `notch_set_state`, `notch_alert`, `notch_set_transcript`, `notch_set_learning`) and DPI auto-scaling (`_auto_ui_scale`, `_apply_ui_scale`). |
| `gui/window.py`, `gui/window_*.py` | `MainWindow` — frameless resizable window, media playback (`QMediaPlayer` / `QGraphicsVideoItem`), audio controls, panel management, and `pyqtSignal` slots. |
| `gui/notch.py`, `gui/notch_pages.py`, `gui/notch_widgets.py`, `gui/notch_theme.py` | `NotchWidget` — top-center macOS Notch minimized shell (`mini_style`: `notch` default, `orb` legacy fallback), lazy-imported 8-screen dock, and in-notch `NotchSettingsOverlay` HUD Matrix (`720×420`), themed via `notch_palette()`. |
| `services/screen_time.py` | Local-only SQLite foreground window time tracker (5s polling when enabled) backing the Notch Screen Time and Home cards. |
| `gui/hud.py` | `HudCanvas` and `HudConversationWidget` (streaming user/assistant transcript with top/bottom gradient fade `HudFadeOverlay`). |
| `gui/docks.py` | `BottomChatDock`, `LeftSearchDock`, `MinimizedDisplaysDock`, `MinimizedDisplayPill`, and `ScreenGlowOverlay` (red vision edge beams tracing symmetrically from Notch sides to bottom-center). |
| `gui/overlays.py`, `gui/settings_overlays.py`, `gui/providers_panel.py` | `SetupOverlay`, `CustomizeOverlay` (HueWheel accent retinting), `PluginManagerOverlay`, `PermissionsDrawerOverlay`, `MemoryOverlay`, `AudioDeviceOverlay`, `ProvidersOverlay`, `ConfirmBanner`, `RemoteKeyOverlay`. |
| `gui/display_windows.py`, `gui/telemetry_*.py` | Floating/dockable display windows (`RemindersDisplayWindow`, `MemoryActionsDisplayWindow`, `TasksDisplayWindow`, `TodoListDisplayWindow`, `TelemetryDisplayWindow`, `MasterTelemetryPanel`). |
| `gui/theme.py` | `C` color palette, dynamic accent retinting (`apply_ui_accent`, `retheme_all_widgets`), `Montserrat` / `keena_font`. |
| `ui/event_bus.py` | `UIEventBus` — thread-safe pub-sub bus (`log`, `alert`, `content`) decoupling worker threads from Qt. |

### The Qt Threading Rule
- **All widgets are created and mutated exclusively on the Qt main thread.**
- Worker threads call methods on `player` (`JarvisUI`), which only emit `pyqtSignal`s on `MainWindow` (e.g., `show_content` → `_content_sig` → `_show_content` slot).
- `JarvisUI` also exposes `_RootShim` (`mainloop()` calling `QApplication.exec()`) for lifecycle compatibility.

### Minimized Notch Mode (`gui/notch.py`, `gui/notch_pages.py`, `mini_style`)
- Configured via `mini_style` in `config/api_keys.json` (`notch` default, or `orb` legacy 58×58 bottom-left reactor fallback; mtime-cached hot-reload in `memory/config_manager.py`, selectable in `CustomizeOverlay` and Notch Settings without restart). JARVIS starts minimized in Notch mode.
- **Three states**:
  1. **Collapsed** (~180×30 px, flush top-center of `MainWindow`'s monitor): `QPainterPath` pill tinted per `SessionState` (`IDLE` subtle slate-accent with `"JARVIS"` label, `LISTENING` pulse + 7-bar audio equalizer radar, `THINKING` shimmer, `ACTING`/`VERIFYING` steady accent, `SPEAKING` widened `~320×30` live caption band, `SLEEPING` dim, `MUTED` grey, `ERROR` red). `HoloAvatar`/`HudCanvas` paint timer is paused while collapsed.
  2. **Expanded 8-Screen Panel** (~640×320 px, smooth `OutBack` + cross-fade & flare pulse): flat-top, 36 px bottom-rounded landscape shell with header (JARVIS mark, title/subtitle, battery chip or Calendar bar, Customize / Pin / Settings / Close buttons), lazy-loaded body stack (`Home`, `System`, `Notes`, `Timers`, `Calendar`, `Clock`, `Links`, `Screen Time`), and bottom scrollable dock bar (`150 ms` slide transitions). All live polling timers pause immediately when collapsed or inactive.
     - **Home**: 12-hour clock (`top-left`), CPU & RAM gauges (`top-right`), Screen Time & Focus cards, and bottom chat box. Typing in the chat box automatically switches the middle area to scrollable Conversation History (with an `Overview` toggle back to cards).
     - **Settings Expansion**: Clicking the gear button expands the Notch itself smoothly to `~720×420` into `NotchSettingsOverlay` (matching HUD Expand Mode: `Settings`, `Audio Core`, `Telemetry`, `Chat Log`, `Tasks`).
     - **Links / Notes / Calendar**: Bookmarks open strictly in Ego Lite or Chrome (never Edge); note deletions and new reminders route through `ConfirmationManager`.
  3. **Full HUD (click on collapsed pill / "Full HUD Window")**: hides the notch, resumes `MainWindow`'s paint timer, and restores `MainWindow` to its previous size and position. Middle-click mutes/unmutes the mic.
- **Vision Edge Glow (`ScreenGlowOverlay`)**: When vision actions observe/capture the display while Notch is active, symmetrical red neon beams start from both edges of the top-center Notch, travel around the screen perimeter, and meet at bottom-center.
- **Proactive priority queue**: confirmation request (highest priority: `CONFIRM` / `CANCEL` + 60 s countdown via user-only `ConfirmationManager.resolve_by_button`), `ContactWatcher` message alerts, background worker `WAITING_APPROVAL` (`APPROVE` / `REJECT`), and timer-finished alerts (`DISMISS`).
- **Desktop safety**: `WA_ShowWithoutActivating` + Windows `WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` (never steals focus, temporarily allowing focus only while a Notch `QLineEdit` / `QPlainTextEdit` is clicked and immediately releasing on blur) and `WDA_EXCLUDEFROMCAPTURE` (`0x11`, absent from screenshots). Retints live via `C` palette / HueWheel (`notch_palette()`).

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
