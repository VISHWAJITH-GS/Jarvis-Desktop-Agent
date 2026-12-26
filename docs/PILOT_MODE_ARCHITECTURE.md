# Pilot Mode: Technical Architecture for Autonomous Desktop Control

Pilot mode is JARVIS's Gemini-driven visual desktop control loop. It observes the entire Windows desktop (foreground apps, taskbars, system tray, desktop icons, and background windows), plans actions using a compact line-oriented command DSL, resolves UI controls through a 4-tier locator cascade, and executes physical mouse/keyboard actions synchronized with click-through visual overlays and hardware-level human override detection.

---

## **1. Core Modules & Responsibilities**

| Component | File Path | Responsibility |
| --- | --- | --- |
| **Control Loop, DSL & Element Locator** | [actions/pilot_mode.py](file:///d:/Projects/JARVIS/actions/pilot_mode.py) | Manages Pilot lifecycle (`STATE`, `_RUN`), emergency stop watcher (`_Stop`), UIA multi-window snapshots, 4-tier `locate_target()`, Gemini loop (`run_pilot()`), and DSL execution. |
| **Physical + Overlay Cursor Driver** | [actions/pilot_cursor.py](file:///d:/Projects/JARVIS/actions/pilot_cursor.py) | Coordinates real Win32 cursor motion (`SetCursorPos` / `mouse_event`) with overlay state emissions via `desktop_input.emit_cursor_state()`. |
| **Trajectory & Cursor Artwork** | [gui/cursor_render.py](file:///d:/Projects/JARVIS/gui/cursor_render.py) | Pure-PIL procedural graphics (`flight()`, `ease()`, `draw_overlay()`): eased arc trajectory, glow trail, target-lock corner brackets, ripples, and action chip. |
| **Click-Through Cursor Overlay** | [gui/overlays.py](file:///d:/Projects/JARVIS/gui/overlays.py#L240-L360) | `GuidedCursorOverlay` Qt widget (`WA_TransparentForMouseEvents`, `WindowTransparentForInput`) mapping physical pixels to logical Qt DPI coordinates. |
| **Click-Through Status Pill** | [gui/pilot_pill.py](file:///d:/Projects/JARVIS/gui/pilot_pill.py) | Top-center HUD capsule (`WS_EX_TRANSPARENT \| WS_EX_NOACTIVATE \| WS_EX_TOOLWINDOW`) updated thread-safely via `_PillBridge`. |
| **DPI Context & Display Metrics** | [actions/display_manager.py](file:///d:/Projects/JARVIS/actions/display_manager.py) | Provides `physical_pixels()` context manager (`SetThreadDpiAwarenessContext(-4)`) for DPI-accurate Win32/UIA/MSS calls. |
| **Local OCR Grounding** | [actions/screen_text.py](file:///d:/Projects/JARVIS/actions/screen_text.py) | Runs Windows WinRT `OcrEngine` via embedded PowerShell for zero-network phrase bounding and secret-prompt detection (`asks_for_secret()`). |
| **Vision Fallback Grounding** | [actions/visual_grounding.py](file:///d:/Projects/JARVIS/actions/visual_grounding.py) | `VisualGroundingSubsystem` multimodal fallback when UIA, SoM, and direct OCR cannot isolate an unnamed or custom control. |
| **Input Bridge & UI Routing** | [actions/desktop_input.py](file:///d:/Projects/JARVIS/actions/desktop_input.py), [gui/facade.py](file:///d:/Projects/JARVIS/gui/facade.py) | Wires cursor state observer `_CURSOR_OBSERVER` on the worker side to Qt signals (`_guided_cursor_sig`) on `_NotchHost`. |
| **Policy & Tiering** | [core/permissions.py](file:///d:/Projects/JARVIS/core/permissions.py#L153), [core/capability_policy.py](file:///d:/Projects/JARVIS/core/capability_policy.py#L180), [core/risk_tiers.py](file:///d:/Projects/JARVIS/core/risk_tiers.py#L345-L355) | Registers `pilot_mode` as `NORMAL` permission, `SYSTEM_ADMIN` capability, and `LOW`/`MEDIUM` dynamic risk tiers. |

---

## **2. End-to-End Execution Pipeline**

```mermaid
flowchart TD
    U["Voice / Text Request"] --> R["Tool Dispatch: pilot_mode(action/goal)"]
    R --> G{"Concurrency Lock (_RUN) + _Stop Watcher"}
    G -->|Busy| B["Return 'Already driving'"]
    G -->|Acquired| S["snapshot_screen_elements()<br/>(Foreground + Taskbar + Tray + Desktop + 3 Windows)"]
    S --> L["Gemini FAST Planner (PROMPT + Screen JSON + History)<br/>Outputs DSL: open | click | move | point | type | press | scroll | wait | done"]
    L --> P["Parse Line -> _execute_command()"]
    P --> T["4-Tier locate_target():<br/>1. UIA (#id / exact / fuzzy)<br/>2. Set-of-Marks + Gemini Vision<br/>3. Local WinRT OCR<br/>4. VisualGroundingSubsystem"]
    T --> C["pilot_cursor.click_with_cursor / move_cursor_to<br/>Arc Flight + Win32 SetCursorPos + GuidedCursorOverlay"]
    C --> V{"User Esc x2 or Mouse Delta > 40px?"}
    V -->|Yes| H["Abort Immediately -> Return 'stopped'"]
    V -->|No & More Rounds <= 8| S
    P -->|done| D["Finish Overlay & Pill -> Return Result"]
```

---

## **3. Activation, Routing, and Concurrency**

1. **Tool Entrypoints:**
   - [`pilot_mode_handler()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L842-L860) accepts `action="on"|"off"|"status"` or a natural-language `goal`.
   - `set_on(True)` sets `STATE["on"] = True`, shows `Ready` on the Pilot pill, and calls `pilot_cursor.takeover_cursor("Pilot Active")`.
   - Idle sessions automatically disable after `IDLE_S = 300` seconds when `_RUN` is unlocked (`active()` check).
   - [`actions/jarvis_control.py`](file:///d:/Projects/JARVIS/actions/jarvis_control.py#L357-L378) also supports activating Guided/Autopilot cursor mode (`"pilot_mode"`, `"autopilot_mode"`, `"guided_mode"`).
2. **Routing Rules ([core/prompt.txt](file:///d:/Projects/JARVIS/core/prompt.txt#L201-L204)):**
   - Interactive UI cursor requests across arbitrary Windows controls route directly to `pilot_mode(goal=...)` rather than `dispatch_background_workflow`, because Pilot takes direct ownership of the shared mouse/keyboard.
   - A non-blocking mutex `_RUN` guarantees only one active Pilot control session runs at a time; in persistent workflows (`core/workflows/models.py`), `pilot_mode` is classified under `DESKTOP_TOOLS` (`MAX_CONCURRENT_DESKTOP_ACTIONS = 1`).
   - [`is_a_request()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L140-L145) distinguishes imperative requests from WH/auxiliary questions (`what`, `how`, `is`, etc.).

---

## **4. Screen Perception: Whole-Display UIA Snapshot**

[`snapshot_screen_elements()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L301-L398) builds a single-pass, cached Win32 UI Automation view across the desktop inside `physical_pixels()` (`DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2`):

1. **Cache Request Setup:** Configures an `IUIAutomationCacheRequest` (`TreeScope = 7`, filtered to `IsOffscreen == False`) caching five properties (`Name`, `ControlType`, `BoundingRectangle`, `IsOffscreen`, and `IsPassword`) to avoid repeated cross-process COM round-trips.
2. **Multi-Surface Coverage (up to `limit = 220` elements, JSON payload trimmed to `160` items / `4000` chars for the prompt):**
   - **Foreground Window:** Captured first (capped at `140` elements).
   - **System Chrome:** Scans `Shell_TrayWnd`, `Shell_SecondaryTrayWnd` (multi-monitor taskbars), and `NotifyIconOverflowWindow` (system tray overflow).
   - **Desktop & Secondary Windows:** Enumerates visible, non-iconic windows via `EnumWindows`, including `Progman` / `WorkerW` (Desktop icons) and up to 3 additional visible top-level windows.
3. **Self-Exclusion:** Filters out JARVIS's own overlay windows (`jarvis`, `pilot pill`, `guidedcursoroverlay`, `notchwidget`) via `_is_jarvis_overlay_title()` so Pilot never clicks its own HUD.
4. **Control Filtering & Output:** Keeps interactive `_CLICKABLE_TYPES` (`Button`, `Hyperlink`, `MenuItem`, `TabItem`, `ListItem`, `CheckBox`, `RadioButton`, `TreeItem`, `SplitButton`, `Edit`, `ComboBox`, `Document`) or named elements as `ScreenElement` records holding physical pixel bounds and `is_password`.

---

## **5. Gemini Command DSL & Multi-Round Execution**

In [`run_pilot()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L753-L840), Gemini (`tier=gemini.FAST`) runs for up to `ROUNDS = 8` think-act cycles. Each round sends the prompt template, user goal, round index, up to 10 lines of recent step history, and the active `snapshot_screen_elements` JSON.

Supported DSL verbs parsed by [`parse()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L109-L137):

| DSL Command | Execution Path | Behavior Details |
| --- | --- | --- |
| `open "target"` | `browser_control` / `open_app` | URLs (`_SITE` regex) open in foreground browser; app names launch via `open_app`. Ends the current round early (`break`) so the next round re-snapshots the newly opened window. |
| `click #ID \| "Name"` | `locate_target()` → `pilot_cursor.click_with_cursor()` | Supports optional `double` and `right` modifiers; flies cursor with target lock before clicking. |
| `move #ID \| "Name"` | `locate_target()` → `pilot_cursor.move_cursor_to()` | Flies OS + overlay cursor to element center without clicking. |
| `point "visual desc"` | `locate_target()` → `pilot_cursor.click_with_cursor()` | Used for unnamed icons/images that require Tier 2–4 visual/OCR grounding. |
| `type [#ID] "text"` | `locate_target()` → `windows_uia(type_text)` | If `#ID` is given, rejects `is_password` controls, clicks to focus, displays typing chip, and types via `windows_uia`. |
| `press KEYS` | `windows_uia(hotkey)` | Dispatches keys/shortcuts (`enter`, `ctrl+t`, `alt+tab`). Arms a `0.3s` Esc cooldown (`stop.quiet_until`) when `esc` is pressed programmatically. |
| `scroll down \| up` | `windows_uia(scroll)` | Converts `up`/`down` into `pageup`/`pagedown` scroll actions. |
| `wait MS` | `time.sleep(...)` | Bounded between `50ms` and `3000ms`. |
| `say "msg"` / `done "summary"` | Return value / cursor state | `done` completes the loop cleanly and updates Pill/Cursor status to green `Done`. |

Repeated `"Could not find element"` errors (`>= 2` identical failed targets) terminate early with `status="not_found"` instead of exhausting all 8 rounds.

---

## **6. 4-Tier Element Grounding (`locate_target`)**

[`locate_target()`](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L583-L618) resolves any `#id`, control label, or visual description cleanly from fastest/most deterministic to broadest fallback:

1. **Tier 1 — UIA Index / Exact / Fuzzy (`_match_uia_element`):**
   - Matches `#id` directly against the live `ScreenElement` snapshot.
   - Falls back to case-insensitive exact `name`, substring match (scored `0.85 + 0.1 * len(want)/len(name)`), or `difflib.SequenceMatcher` fuzzy ratio (accepted if `>= 0.72`).
2. **Tier 2 — Set-of-Marks + Gemini Vision (`_locate_with_som`):**
   - Captures the full virtual desktop (`mss.monitors[0]`) under `physical_pixels()`.
   - Draws numbered red index badges (`1..120`) at each captured UIA element's top-left corner and queries Gemini Vision (`FAST` tier) for the single matching tag integer.
3. **Tier 3 — Local Windows OCR (`_locate_with_ocr` + [actions/screen_text.py](file:///d:/Projects/JARVIS/actions/screen_text.py)):**
   - Captures the foreground window first (or full display fallback), invokes WinRT `Windows.Media.Ocr.OcrEngine` locally via PowerShell (2x upscale when `max(w, h) <= 2000`), and matches multi-word target phrases in `screen_text.find()` to compute the exact bounding center. Zero external network calls.
4. **Tier 4 — Gemini Multimodal Visual Grounding (`_locate_with_visual_grounding` + [actions/visual_grounding.py](file:///d:/Projects/JARVIS/actions/visual_grounding.py)):**
   - Calls `VisualGroundingSubsystem().ground_element()` to infer pixel bounds on desktop preview frames (enforcing password UIA and OCR secret checks prior to sending screenshots).

---

## **7. Cursor Trajectory Physics & Click-Through Overlays**

1. **Coordinated OS + Overlay Trajectory ([actions/pilot_cursor.py](file:///d:/Projects/JARVIS/actions/pilot_cursor.py#L97-L143), [gui/cursor_render.py](file:///d:/Projects/JARVIS/gui/cursor_render.py#L51-L65)):**
   - `glide_to(tx, ty)` samples `8–28` points over `0.20s–0.42s` along a cosine-eased upward arc (`ease(t) = 0.5 - 0.5 * cos(pi * t)`, arc height `min(140, dist / 4) * sin(pi * e)`).
   - At each step, if `drive_os_cursor=True`, it moves the physical Windows mouse with `ctypes.windll.user32.SetCursorPos` inside `physical_pixels()`, records its own expected cursor position via `stop.mark()`, and pushes state via `desktop_input.emit_cursor_state()`.
   - `_physical_click_at()` synthesizes Win32 `mouse_event` left or right (`double` or single) button transitions.
2. **Guided Cursor Overlay ([gui/overlays.py](file:///d:/Projects/JARVIS/gui/overlays.py#L240-L360)):**
   - Runs strictly on the Qt UI thread (`_guided_cursor_sig` / `_guided_cursor_hide_sig` in `gui/facade.py`) with `WindowTransparentForInput` and `WA_TransparentForMouseEvents` so all mouse events pass directly to underlying apps.
   - Divides incoming physical Win32 coordinates and target rectangles by per-monitor `devicePixelRatio()` (`_dpr_for(x, y)`), tracks a 14-point trail, and composites PIL artwork: fading trail, expanding/locking target corner brackets, click ripple, spinning thinking arc, color-coded dart, and HUD status chip.
3. **Top-Center Pilot Status Pill ([gui/pilot_pill.py](file:///d:/Projects/JARVIS/gui/pilot_pill.py)):**
   - Renders a 3× supersampled capsule (`440×44` logical px) onto a click-through Win32 `WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` QWidget updated over `_PillBridge.update_sig`, showing busy/done/halt color state, rotating crosshair reticle, step number, active command, `ESC×2` hint, and elapsed timer.

---

## **8. Safety Guardrails & Human-Override Stops**

1. **Instant Human Override (`_Stop` in [actions/pilot_mode.py](file:///d:/Projects/JARVIS/actions/pilot_mode.py#L156-L194)):**
   - **Double-Esc Abort:** A daemon thread (`pilot-esc`) polls `GetAsyncKeyState(0x1B)` every `25ms`; two Escape presses within `1.0s` immediately set `stop.why` and halt execution.
   - **Physical Mouse Grab Detection:** Before every round, every DSL line, and **every single intermediate frame inside `glide_to()`**, `_Stop.moved()` checks Manhattan cursor drift from `stop.cursor`. If the user nudges the mouse more than `MOVED_PX = 40` pixels, Pilot aborts mid-flight (`finish_cursor("stopped", ...)`).
2. **Credential & Secret Field Blocking:**
   - `type #ID "text"` checks `el.is_password` (`EditControl` + UIA `CachedIsPassword`) and immediately returns `"Blocked: Pilot never types into password fields."`
   - Tier 4 visual grounding refuses screenshots whenever `ui_tree_manager.has_password_field()` or local OCR `screen_text.asks_for_secret()` matches `password`, `passcode`, `pin`, `otp`, `cvv`, or localized equivalents.
   - `PROMPT` explicitly forbids typing passwords, PINs, or card numbers, or making unrequested deletions/changes.
3. **Risk-Tier Escalation ([core/risk_tiers.py](file:///d:/Projects/JARVIS/core/risk_tiers.py#L345-L355)):**
   - Mode toggles/status checks run at `RiskTier.LOW`.
   - `goal` instructions referencing destructive or high-impact keywords (`delete`, `remove`, `format`, `shutdown`, `restart`, `uninstall`, `pay`, `purchase`, `buy`, `send email`) elevate dynamically to `RiskTier.MEDIUM`.
