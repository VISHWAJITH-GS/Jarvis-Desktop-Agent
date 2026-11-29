# Concurrency Model & Thread Boundaries

1. **Qt Main Thread (`ui.py` / `gui/`)**: Owns `QApplication`. All UI updates from workers must go through `ui/event_bus.py` signals. No blocking I/O on this thread.
2. **Voice Session Asyncio Thread (`main.py` -> `core/live_session.py`)**: Single `asyncio` loop owning the `Engine` session. `send_tool_response()` must never block `receive()`.
3. **Audio Capture Thread (`sounddevice.InputStream`)**: Feeds `EchoGuard`, `WakeWordDetector`, and thread-safe audio queues. Never touches Qt or `asyncio` directly.
4. **Audio Playback Thread (`sounddevice.RawOutputStream`)**: Pulls 24 kHz PCM chunks and feeds `VisemeStream`.
5. **Wake Word Inference Thread (`core/wake_word.py`)**: Runs OpenWakeWord while `SLEEPING`.
6. **Global Hotkey Thread (`core/hotkey.py`)**: Keyboard listener.
7. **Tool Execution Worker Threads (`core/tool_dispatcher.py`, `core/dispatcher.py`, `plugins/`)**: Bounded `ThreadPoolExecutor` / `threading.Thread`.
8. **Dashboard Server Thread (`dashboard/server.py`)**: FastAPI/Uvicorn.
