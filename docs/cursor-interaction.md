# Windows cursor interaction

## Paths and coordinate contract

The live screen hook in `main.py` sends the primary display through `screen_processor` and `ToolDispatcher`. The JPEG and its own metadata travel in the same pending vision request. The two-value `_capture_screen()` hook remains available. Live capture, desktop observation and visual grounding share the 1920 × 1080 limit in `DisplayManager.generate_preview`. A Full HD display retains its native pixels. Larger images scale proportionally to fit. To restore the previous limits, use 1440 × 900 for the shared default and pass 1280, 720, 82 explicitly for live capture. `computer_control.screenshot` saves a native image in the existing safe location and returns the frame metadata. `computer_use.capture_desktop` returns both `frame` and `preview_frame`. It does not attach pixels to the conversation.

All these paths use `DisplayManager`. Windows workers enter per-monitor-aware V2 mode and restore the previous thread context. MSS captures physical pixels. Each frame describes its own `frame_id`, `display_id` (0 for virtual desktop), image width and height, native size, physical crop origin, timestamp, per-axis scale and monitor list. Monitor entries carry index, device name, physical bounds, effective DPI and scale factor. The foreground handle and PID are retained locally.

* Legacy x,y and drag endpoints default to physical desktop pixels. They may be negative. UIA rectangles and `screen_find` results already use this space.
* For image pixels pass the ID belonging to the exact supplied image. `frame_id` implies `coordinate_space="image"`. An optional `display_id` must agree. A preview and a native capture have different IDs. Browser viewport coordinates and arbitrary resized files are ineligible.
* Each axis maps as `origin + floor(pixel * native_size / image_size)`. The inverse uses `floor((desktop - origin) * image_size / native_size)`. The scales are image size divided by native size. DPI is metadata for layout checks. Applying it again would double-scale the coordinates. Right and bottom edges are exclusive. One preview pixel can cover multiple native pixels. Use native crops for fine work.
* A new native capture supersedes the previous capture and all its derivatives. Up to 15 derived frames are retained with the native capture. They share its 30-second lifetime. A layout, DPI or foreground change, conflicting space, invalid point, unknown frame or unavailable metric stops the action. Frame-based input also compares native pixels near the target. A hover animation or blinking caret can cause a conservative refusal.
* Named actions prefer a unique, enabled, visible UIA match in the foreground window. A missing match may send the full desktop preview and query to the configured Gemini provider. Use `uia_only=true` to suppress that fallback. A visual match must be unique with confidence at least 0.85. An automation ID requires UIA. Duplicates stop the action. The controller rechecks the hit window and available UIA identity and bounds before pressing. Plain coordinates stay exact. A matching label or ID can center a click on a recognized control. `exact=true` suppresses centering while retaining identity checks. Omit the label for canvas points.

## Use and configuration

Both `computer_control` and `computer_use` accept the following action payloads through the existing action registry. Substitute measured coordinates and IDs from the current display. No settings changes or new packages are required.

```json
{"action":"move","x":640,"y":300,"duration":0.8}
{"action":"click","name":"Probe dot","control_type":"Button","uia_only":true}
{"action":"click","frame_id":"REPLACE_WITH_CAPTURE_ID","x":91,"y":135,"exact":true}
{"action":"drag","x1":200,"y1":360,"x2":600,"y2":410,"duration":1.2}
{"action":"scroll","x":470,"y":590,"direction":"down","amount":3}
```

* Use `duration` in seconds from 0.05 through 5. The defaults are 0.3 for motion, 0.2 for the approach to a drag, and 0.5 for dragging. The controller samples an eased trajectory at about 60 Hz. It skips gaps on approach and refuses drags across gaps. It never presses a button for a move.
* Buttons are left, middle and right. Use `right_click`, `double_click` or `clicks` of 1 or 2. `drag_and_drop` also accepts start_x, start_y, end_x and end_y. Use optional `modifiers` from ctrl, shift and alt for click, drag or scroll. The wheel uses 1–300 notches in up, down, left or right directions.
* Prefer one drag. For separate operations, send `button_down` at a point, one or more `move` calls, then `button_up` with the same button at the current position. A watchdog releases an abandoned hold after 10 seconds. One action owns the pointer at a time. Competing calls can receive `pointer_busy`.
* Cancel with `cancel_pointer`, an existing voice interrupt, Ctrl+Alt+K, orchestrator emergency stop or the worker cancellation event. Physical input, cursor drift, lost focus and PyAutoGUI fail-safe corners stop automation. Cleanup sends only releases for owned inputs. A release can finish an in-progress drag or click. Inspect the result before issuing a new command. Cancellation cannot undo input already delivered.
* Direct handlers retain strings. The registry and engine expose `ActionResult` with requested and executed coordinates, method and an error code on failure. A successful move checks exact landing. A physical click or drag checks cursor, focus and pressed/released state. Named clicks and wheel actions additionally require a nearby pixel change. This evidence does not establish application-level success. Verify the intended application outcome separately. `failed` or `unverified` with `retry=false` stops automatic replay. The pointer logger records IDs, geometry, target method and outcome. It omits labels, typed text, titles and pixel content.

## Verification and acceptance

Run `python -m pytest -q tests/test_pointer.py tests/test_windows_uia.py` for the mocked checks. They require no real mouse movement, screenshots or model service. For the manual checks use a disposable Windows session, a non-elevated browser, an empty desktop and [the local probe](cursor-probe.html). Open the file locally, keep the probe foreground and send the actions from the existing assistant. Use native desktop coordinates or the exact frame attached to the image. The probe's event positions are CSS pixels and serve only as a local cross-check. Repeat on each display and through both tools.

| Case | Pass criteria |
| --- | --- |
| 100%, 125%, 150% and mixed DPI | Move to each square using native and preview coordinates. The motion is visible. The final native cursor equals the computed point with no offset from DPI. No button event occurs. |
| Secondary display left of or above primary, staggered monitors | Negative coordinates land on the correct monitor. Gap targets, exclusive edges, an invalid monitor index and a drag through a gap cause no press. |
| Small UIA target and canvas | Click the 12 CSS pixel button by name and type ten times. Require ten increments, each with one down and up. Click an off-center square with exact coordinates. The point stays on that square. |
| Stale and changed target | Supersede a frame, wait over 30 seconds, change scale, or move the target while approaching. Each affected call stops before pressing. A duplicate label must never pick an arbitrary control. |
| Drag and split hold | Drag between squares. One continuous line, one down and one up, and no ink on the next unheld move. Repeat with split operations. Omit the up and check that the hold expires. |
| Wheel | Scroll the striped area vertically and horizontally. Confirm the correct wheel axis and visible change. A static area with no change returns unverified. |
| Focus, takeover and cancellation | During a slow click or Ctrl-drag, independently switch windows, move the physical mouse, type a key, cancel the task, and trigger the primary-corner fail-safe. Each trial stops further input at the next check. No automated retry or stuck modifier/button is permitted. |
| Failure and privacy | Disconnect a display, obstruct a target or simulate an unavailable model. Confirm a structured refusal. Inspect pointer, telemetry and audit logs for coordinates and status without labels or image data. |

The checks are sampled. A simultaneous hardware event can race an injection. A blocked UIA or model call may delay the response, so input is checked again on return. Screen changes such as animations can confound visual verification. Physical input requires an interactive Windows desktop with the existing PyAutoGUI and pywin32 dependencies. Secure desktops and elevated targets are outside the supported path.

## Rollback

Cancel any active gesture, check for released inputs and stop JARVIS. Revert the cursor change as one revision, including both tool schemas, capture hooks, dispatcher changes and the pointer helper. Restart so the action loader refreshes the manifest and discards old frame IDs. Check the previous tool declarations and a harmless move in the disposable session. No keys, persistent monitor calibration or database migration need to be reverted.
