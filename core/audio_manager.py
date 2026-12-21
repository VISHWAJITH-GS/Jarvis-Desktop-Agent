"""
core/audio_manager.py — Centralized, Crash-Safe Audio & Bluetooth Hot-Switch Manager.

Single authoritative owner of:
  - Microphone (input) and speaker (output) stream lifecycles
  - Hardware sample-rate negotiation & real-time resampling (16 kHz in / 24 kHz out)
  - Safe PortAudio re-scanning (NEVER calls sd._terminate() while any stream is open)
  - In-place, thread-safe hot-switching without tearing down the Gemini Live session
  - Continuous Windows CoreAudio / Bluetooth connect, disconnect, and reconnect monitoring
  - Hybrid Bluetooth routing (built-in mic while sleeping / BT mic in conversation)
  - Structured [AudioManager] diagnostic events and live UI status snapshots
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import logging
import threading
import time
from typing import Any, Callable, Deque, Dict, Optional, Set, Tuple

from core import audio_devices

logger = logging.getLogger(__name__)

# UI status indicator constants
STATUS_CONNECTED = "Connected"
STATUS_DISCONNECTED = "Disconnected"
STATUS_INITIALIZING = "Initializing"
STATUS_SWITCHING = "Switching"
STATUS_FAILED = "Failed"
STATUS_SYSTEM_DEFAULT = "Using system default"

TARGET_INPUT_RATE = 16000
TARGET_OUTPUT_RATE = 24000
DEFAULT_BLOCKSIZE = 1024
OPEN_TIMEOUT_S = 5.0


@dataclass
class AudioEvent:
    timestamp: str
    event_type: str
    prev_input: str
    new_input: str
    prev_output: str
    new_output: str
    result: str
    sample_rate: str
    failure_reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "event_type": self.event_type,
            "prev_input": self.prev_input,
            "new_input": self.new_input,
            "prev_output": self.prev_output,
            "new_output": self.new_output,
            "result": self.result,
            "sample_rate": self.sample_rate,
            "failure_reason": self.failure_reason,
        }


_active_manager: Optional["AudioManager"] = None
_active_manager_lock = threading.Lock()


def set_audio_manager(mgr: Optional["AudioManager"]) -> None:
    global _active_manager
    with _active_manager_lock:
        _active_manager = mgr


def get_audio_manager() -> Optional["AudioManager"]:
    with _active_manager_lock:
        return _active_manager


def _run_with_timeout(
    fn: Callable[[], Any], timeout_s: float = OPEN_TIMEOUT_S
) -> Tuple[bool, Any, Optional[Exception]]:
    """Run a potentially blocking PortAudio stream operation under a hard timeout."""
    done = threading.Event()
    box: Dict[str, Any] = {"value": None, "error": None}

    def _worker() -> None:
        try:
            box["value"] = fn()
        except Exception as exc:
            box["error"] = exc
        finally:
            done.set()

    t = threading.Thread(target=_worker, daemon=True, name="audio-op-guard")
    t.start()
    if not done.wait(timeout=max(0.5, float(timeout_s))):
        return False, None, TimeoutError(f"Audio operation timed out after {timeout_s:.1f}s")
    if box["error"] is not None:
        return False, None, box["error"]
    return True, box["value"], None


class AudioManager:
    """
    Centralized audio stream & Bluetooth hot-switching controller for JARVIS.
    Serialized lock hierarchy:
      - _transition_lock: high-level hybrid sleep/conversation transitions
      - _switch_lock: stream lifecycle (open, close, rescan, switch)
      - _io_lock: fast non-blocking guard around active _out_stream writes
      - _state_lock: snapshot fields and diagnostic ring buffer
    """

    def __init__(
        self,
        target_input_rate: int = TARGET_INPUT_RATE,
        target_output_rate: int = TARGET_OUTPUT_RATE,
        blocksize: int = DEFAULT_BLOCKSIZE,
        on_status_change: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_log: Optional[Callable[[str], None]] = None,
        poll_interval_s: float = 1.5,
        bt_settle_s: float = 0.8,
        open_timeout_s: float = OPEN_TIMEOUT_S,
    ):
        self._target_in_rate = int(target_input_rate)
        self._target_out_rate = int(target_output_rate)
        self._blocksize = int(blocksize)
        self._on_status_change = on_status_change
        self._on_log = on_log
        self._poll_interval_s = float(poll_interval_s)
        self._bt_settle_s = float(bt_settle_s)
        self._open_timeout_s = float(open_timeout_s)

        self._switch_lock = threading.RLock()
        self._io_lock = threading.RLock()
        self._state_lock = threading.RLock()
        self._transition_lock = threading.RLock()

        self._initialized = False
        self._shutdown_called = False
        self._stop_event = threading.Event()
        self._monitor_thread: Optional[threading.Thread] = None

        self._in_stream: Any = None
        self._out_stream: Any = None
        self._user_in_callback: Optional[Callable[[Any, int, Any, Any], None]] = None

        self._preferred_input: str = ""
        self._preferred_output: str = ""
        self._wake_mic_name: str = ""
        self._active_input_name: str = audio_devices.DEFAULT_LABEL
        self._active_output_name: str = audio_devices.DEFAULT_LABEL
        self._active_input_idx: Optional[int] = None
        self._active_output_idx: Optional[int] = None
        self._hw_input_rate: int = self._target_in_rate
        self._hw_output_rate: int = self._target_out_rate
        self._output_latency: float = 0.20

        self._input_status: str = STATUS_INITIALIZING
        self._output_status: str = STATUS_INITIALIZING
        self._init_status: str = STATUS_INITIALIZING
        self._switching_status: str = "Idle"
        self._bluetooth_connected: bool = False
        self._bluetooth_device: str = ""
        self._last_error: str = ""

        self._last_default_out: Tuple[Optional[str], Optional[str]] = (None, None)
        self._last_default_in: Tuple[Optional[str], Optional[str]] = (None, None)
        self._last_snapshot: Set[str] = set()
        self._recovering_output = False

        self._routing_mode: str = "auto_hybrid"
        self._active_input_role: str = "builtin"
        self._transition_state: str = "idle"
        self._last_frame_received_ts: float = 0.0
        self._a2dp_restored: bool = True
        self._builtin_mic_name: str = ""
        self._bluetooth_mic_name: str = ""

        self._events: Deque[AudioEvent] = deque(maxlen=100)
        self._last_log_sig: str = ""

        audio_devices.configure(self._target_in_rate, self._target_out_rate)

    # ── Properties ───────────────────────────────────────────────────────────

    @property
    def initialized(self) -> bool:
        with self._state_lock:
            return self._initialized

    @property
    def output_latency(self) -> float:
        with self._state_lock:
            return self._output_latency

    @property
    def active_input_name(self) -> str:
        with self._state_lock:
            return self._active_input_name

    @property
    def active_output_name(self) -> str:
        with self._state_lock:
            return self._active_output_name

    @property
    def routing_mode(self) -> str:
        with self._state_lock:
            return self._routing_mode

    @property
    def transition_state(self) -> str:
        with self._state_lock:
            return self._transition_state

    @property
    def active_input_role(self) -> str:
        with self._state_lock:
            return self._active_input_role

    @property
    def builtin_mic_name(self) -> str:
        with self._state_lock:
            return self._builtin_mic_name

    @property
    def bluetooth_mic_name(self) -> str:
        with self._state_lock:
            return self._bluetooth_mic_name

    @property
    def a2dp_restored(self) -> bool:
        with self._state_lock:
            return self._a2dp_restored

    def set_routing_mode(self, mode: str) -> None:
        from memory import config_manager

        config_manager.save_audio_routing_mode(mode)
        with self._state_lock:
            self._routing_mode = config_manager.get_audio_routing_mode()
        self._notify_status()

    def set_wake_microphone(self, mic_name: str) -> None:
        """Update configured wake-word microphone name."""
        with self._state_lock:
            self._wake_mic_name = (mic_name or "").strip()
            self._builtin_mic_name = self._wake_mic_name
        self._notify_status()

    def set_input_callback(self, callback: Optional[Callable[[Any, int, Any, Any], None]]) -> None:
        """Register or replace the consumer callback receiving 16 kHz mono int16 mic frames."""
        with self._state_lock:
            self._user_in_callback = callback

    # ── Structured Logging & Status Snapshot ─────────────────────────────────

    def _log_ui(self, msg: str) -> None:
        if self._on_log:
            try:
                self._on_log(msg)
            except Exception:
                pass

    def _emit_event(
        self,
        event_type: str,
        prev_in: str,
        new_in: str,
        prev_out: str,
        new_out: str,
        result: str,
        sample_rate: str = "",
        failure_reason: str = "",
        console_line: Optional[str] = None,
    ) -> None:
        ev = AudioEvent(
            timestamp=time.strftime("%Y-%m-%d %H:%M:%S"),
            event_type=event_type,
            prev_input=prev_in,
            new_input=new_in,
            prev_output=prev_out,
            new_output=new_out,
            result=result,
            sample_rate=sample_rate,
            failure_reason=failure_reason,
        )
        with self._state_lock:
            self._events.append(ev)

        line = console_line or (
            f"[AudioManager] {event_type} | in: {prev_in} -> {new_in} | "
            f"out: {prev_out} -> {new_out} | rate={sample_rate or 'n/a'} | {result}"
            + (f" ({failure_reason})" if failure_reason else "")
        )
        sig = f"{event_type}|{new_in}|{new_out}|{result}|{failure_reason}"
        if sig != self._last_log_sig:
            self._last_log_sig = sig
            logger.info("%s", line)
            print(line)

    def get_status(self) -> Dict[str, Any]:
        """Return a thread-safe snapshot of all audio devices, rates, and indicators."""
        with self._state_lock:
            bt_status = (
                f"{STATUS_CONNECTED} ({self._bluetooth_device})"
                if self._bluetooth_connected and self._bluetooth_device
                else (STATUS_CONNECTED if self._bluetooth_connected else STATUS_DISCONNECTED)
            )
            return {
                "input_device": self._active_input_name,
                "output_device": self._active_output_name,
                "preferred_input": self._preferred_input or audio_devices.DEFAULT_LABEL,
                "preferred_output": self._preferred_output or audio_devices.DEFAULT_LABEL,
                "input_status": self._input_status,
                "output_status": self._output_status,
                "bluetooth_connected": self._bluetooth_connected,
                "bluetooth_device": self._bluetooth_device,
                "bluetooth_status": bt_status,
                "input_sample_rate": self._hw_input_rate,
                "output_sample_rate": self._hw_output_rate,
                "target_input_rate": self._target_in_rate,
                "target_output_rate": self._target_out_rate,
                "init_status": self._init_status,
                "switching_status": self._switching_status,
                "last_error": self._last_error,
                "output_latency": self._output_latency,
                "routing_mode": self._routing_mode,
                "active_input_role": self._active_input_role,
                "transition_state": self._transition_state,
                "builtin_microphone": self._builtin_mic_name,
                "bluetooth_microphone": self._bluetooth_mic_name,
                "active_wake_mic": self._wake_mic_name or self._builtin_mic_name or self._active_input_name,
                "a2dp_restored": self._a2dp_restored,
                "recent_events": [e.to_dict() for e in list(self._events)[-10:]],
            }

    def _notify_status(self) -> None:
        if self._on_status_change:
            try:
                self._on_status_change(self.get_status())
            except Exception as exc:
                logger.debug("[AudioManager] on_status_change error: %s", exc)

    # ── Centralized Startup Initialization ───────────────────────────────────

    def initialize(
        self,
        input_callback: Optional[Callable[[Any, int, Any, Any], None]] = None,
        preferred_input: Optional[str] = None,
        preferred_output: Optional[str] = None,
        start_monitor: bool = True,
    ) -> Dict[str, Any]:
        """Single-flight audio initialization called once at JARVIS startup."""
        with self._switch_lock:
            if input_callback is not None:
                self.set_input_callback(input_callback)

            if self._initialized and not self._shutdown_called:
                if self._in_stream is None:
                    self._open_input_locked(self._preferred_input, reason="ensure_input")
                if self._out_stream is None:
                    self._open_output_locked(self._preferred_output, reason="ensure_output")
                return self.get_status()

            self._shutdown_called = False
            self._stop_event.clear()

            with self._state_lock:
                self._init_status = STATUS_INITIALIZING
                self._input_status = STATUS_INITIALIZING
                self._output_status = STATUS_INITIALIZING
                self._switching_status = STATUS_INITIALIZING
            self._notify_status()

            from memory.config_manager import (
                get_audio_routing_mode,
                get_bluetooth_microphone,
                get_builtin_microphone,
                get_conversation_microphone,
                get_input_device,
                get_output_device,
                get_wake_microphone,
            )

            self._routing_mode = get_audio_routing_mode()
            self._wake_mic_name = get_wake_microphone().strip()
            conv_mic = get_conversation_microphone().strip() or get_input_device().strip()
            self._preferred_input = (preferred_input if preferred_input is not None else conv_mic).strip()
            self._preferred_output = (preferred_output if preferred_output is not None else get_output_device()).strip()

            # Single-flight cached endpoint discovery (no redundant rescans)
            active_inputs = [d for d in audio_devices.list_devices("input") if d != audio_devices.DEFAULT_LABEL]
            audio_devices.list_devices("output")

            self._refresh_endpoint_baseline()

            cfg_builtin = (get_builtin_microphone() or "").strip()
            if cfg_builtin and not audio_devices.is_bluetooth_device(cfg_builtin):
                self._builtin_mic_name = cfg_builtin
            else:
                self._builtin_mic_name = audio_devices.find_builtin_microphone() or self._pick_builtin_from(active_inputs) or ""
            self._bluetooth_mic_name = (
                get_bluetooth_microphone()
                or audio_devices.find_bluetooth_microphone(self._preferred_input)
                or self._preferred_input
            )

            # Determine initial microphone without forcing a disconnected BT headset open
            if preferred_input is None and self._routing_mode in ("auto_hybrid", "built_in_only"):
                target_in = self._builtin_mic_name or audio_devices.DEFAULT_LABEL
                self._active_input_role = "builtin"
            elif (
                self._preferred_input
                and audio_devices.is_bluetooth_device(self._preferred_input)
                and self._preferred_input not in active_inputs
            ):
                target_in = self._preferred_input
                self._active_input_role = "builtin"
            else:
                target_in = self._preferred_input
                if target_in and target_in not in active_inputs:
                    self._active_input_role = "builtin"
                else:
                    self._active_input_role = "bluetooth" if audio_devices.is_bluetooth_device(target_in) else "builtin"

            target_out = self._preferred_output

            # Open output first, then input
            out_ok = self._open_output_locked(target_out, reason="startup")
            in_ok = self._open_input_locked(target_in, reason="startup")

            with self._state_lock:
                self._initialized = True
                if out_ok and in_ok:
                    if self._input_status == STATUS_SYSTEM_DEFAULT or self._output_status == STATUS_SYSTEM_DEFAULT:
                        self._init_status = STATUS_SYSTEM_DEFAULT
                    else:
                        self._init_status = STATUS_CONNECTED
                elif out_ok or in_ok:
                    self._init_status = STATUS_SYSTEM_DEFAULT
                else:
                    self._init_status = STATUS_FAILED
                self._switching_status = "Idle"

            self._update_bluetooth_presence()
            self._notify_status()

            if start_monitor:
                self.start_monitor()

            return self.get_status()

    @staticmethod
    def _pick_builtin_from(inputs: list[str]) -> Optional[str]:
        candidates = [
            d
            for d in inputs
            if not audio_devices.is_bluetooth_device(d)
            and not any(ex in d.lower() for ex in audio_devices.EXCLUDED_INPUT_KEYWORDS)
        ]
        if candidates:
            for pref in ("array", "realtek", "conexant", "intel", "internal", "integrated", "microphone"):
                for d in candidates:
                    if pref in d.lower():
                        return d
            return candidates[0]
        return audio_devices.find_builtin_microphone()

    # ── Unified Stream Open / Close Internals (called under _switch_lock) ─────

    def _close_stream_locked(self, kind: str) -> None:
        if kind == "input":
            st = self._in_stream
            self._in_stream = None
        else:
            with self._io_lock:
                st = self._out_stream
                self._out_stream = None
        if st is not None:
            try:
                _run_with_timeout(lambda: (st.stop(), st.close()), timeout_s=2.0)
            except Exception as exc:
                logger.debug("[AudioManager] Error closing %s stream: %s", kind, exc)
            finally:
                audio_devices.register_active_stream(-1)

    def _close_input_locked(self) -> None:
        self._close_stream_locked("input")

    def _close_output_locked(self) -> None:
        self._close_stream_locked("output")

    def _resolve_display_for_index(self, idx: Optional[int], fallback_name: str, kind: str) -> str:
        if idx is None:
            _ep_id, ep_name = audio_devices.get_current_default_endpoint(kind)
            return ep_name or fallback_name or audio_devices.DEFAULT_LABEL
        if fallback_name and fallback_name != audio_devices.DEFAULT_LABEL:
            return fallback_name
        try:
            import sounddevice as sd

            info = sd.query_devices(idx)
            raw_name = (info.get("name") or "").strip() if isinstance(info, dict) else ""
            return raw_name or audio_devices.DEFAULT_LABEL
        except Exception:
            return audio_devices.DEFAULT_LABEL

    def _open_stream_locked(self, kind: str, requested_name: str, reason: str = "switch") -> bool:
        import sounddevice as sd

        is_in = kind == "input"
        target_rate = self._target_in_rate if is_in else self._target_out_rate
        prev_in = self._active_input_name
        prev_out = self._active_output_name
        self._close_stream_locked(kind)

        wanted = (requested_name or "").strip()
        is_default_req = not wanted or wanted == audio_devices.DEFAULT_LABEL
        using_fallback = False

        if is_default_req:
            target_idx = None
            hw_rate = audio_devices.find_supported_rate(None, kind, target_rate)
            chosen_label = self._resolve_display_for_index(None, audio_devices.DEFAULT_LABEL, kind)
        else:
            target_idx, hw_rate = audio_devices.resolve_with_rate(wanted, kind)
            if target_idx is None or hw_rate is None:
                using_fallback = True
                target_idx = None
                hw_rate = audio_devices.find_supported_rate(None, kind, target_rate)
                chosen_label = self._resolve_display_for_index(None, audio_devices.DEFAULT_LABEL, kind)
            else:
                chosen_label = self._resolve_display_for_index(target_idx, wanted, kind)

        if hw_rate is None:
            err_msg = f"No usable sample rate found for {kind} '{wanted or audio_devices.DEFAULT_LABEL}'"
            with self._state_lock:
                if is_in:
                    self._input_status = STATUS_FAILED
                else:
                    self._output_status = STATUS_FAILED
                self._last_error = err_msg
            self._emit_event(
                f"{kind}_init_failed",
                prev_in,
                wanted or audio_devices.DEFAULT_LABEL if is_in else prev_in,
                prev_out,
                prev_out if is_in else (wanted or audio_devices.DEFAULT_LABEL),
                "failed",
                sample_rate="none",
                failure_reason=err_msg,
            )
            return False

        def _start_at(dev_idx: Optional[int], rate: int):
            blk = max(256, int(round(self._blocksize * (float(rate) / float(target_rate)))))

            def _wrapped_in_cb(indata, frames, time_info, status) -> None:
                self._last_frame_received_ts = time.monotonic()
                cb = self._user_in_callback
                if cb is None:
                    return
                try:
                    curr_rate = int(getattr(self._in_stream, "samplerate", rate) or rate)
                    if curr_rate != self._target_in_rate:
                        resampled = audio_devices.resample_pcm_int16(indata, curr_rate, self._target_in_rate)
                        cb(resampled, len(resampled), time_info, status)
                    else:
                        cb(indata, frames, time_info, status)
                except Exception as cb_err:
                    logger.debug("[AudioManager] Input callback error: %s", cb_err)

            def _create():
                if is_in:
                    st = sd.InputStream(
                        samplerate=rate,
                        channels=1,
                        dtype="int16",
                        blocksize=blk,
                        device=dev_idx,
                        callback=_wrapped_in_cb,
                    )
                else:
                    st = sd.RawOutputStream(
                        samplerate=rate,
                        channels=1,
                        dtype="int16",
                        blocksize=blk,
                        device=dev_idx,
                    )
                st.start()
                return st

            return _run_with_timeout(_create, timeout_s=self._open_timeout_s)

        ok, stream_or_none, err = _start_at(target_idx, hw_rate)

        # If target device failed at the negotiated rate, try device default/fallback rates once
        if not ok and target_idx is not None:
            for alt_rate in (48000, 44100, 16000):
                if alt_rate == hw_rate:
                    continue
                ok, stream_or_none, err = _start_at(target_idx, alt_rate)
                if ok and stream_or_none is not None:
                    hw_rate = alt_rate
                    break

        # Final fallback to system default device
        if not ok and target_idx is not None:
            using_fallback = True
            fallback_rate = audio_devices.find_supported_rate(None, kind, target_rate)
            if fallback_rate is not None:
                hw_rate = fallback_rate
                target_idx = None
                chosen_label = self._resolve_display_for_index(None, audio_devices.DEFAULT_LABEL, kind)
                ok, stream_or_none, err = _start_at(None, hw_rate)

        if not ok or stream_or_none is None:
            err_msg = str(err or f"Unknown {kind} stream error")
            with self._state_lock:
                if is_in:
                    self._input_status = STATUS_FAILED
                else:
                    self._output_status = STATUS_FAILED
                self._last_error = err_msg
            self._emit_event(
                f"{kind}_init_failed",
                prev_in,
                chosen_label if is_in else prev_in,
                prev_out,
                prev_out if is_in else chosen_label,
                "failed",
                sample_rate=f"{hw_rate} Hz",
                failure_reason=err_msg,
            )
            return False

        if is_in:
            self._in_stream = stream_or_none
        else:
            with self._io_lock:
                self._out_stream = stream_or_none
        audio_devices.register_active_stream(+1)

        actual_rate = int(getattr(stream_or_none, "samplerate", hw_rate) or hw_rate)
        lat = self._output_latency
        if not is_in:
            lat = 0.20
            try:
                raw_lat = float(getattr(stream_or_none, "latency", 0.0) or 0.0)
                if 0.0 < raw_lat < 1.0:
                    lat = raw_lat
            except Exception:
                pass

        with self._state_lock:
            status_val = STATUS_SYSTEM_DEFAULT if using_fallback else STATUS_CONNECTED
            if is_in:
                self._active_input_idx = target_idx
                self._active_input_name = chosen_label
                self._hw_input_rate = actual_rate
                self._input_status = status_val
            else:
                self._active_output_idx = target_idx
                self._active_output_name = chosen_label
                self._hw_output_rate = hw_rate
                self._output_latency = lat
                self._output_status = status_val
            if not using_fallback:
                self._last_error = ""

        if is_in:
            rate_desc = f"{hw_rate} Hz -> {target_rate} Hz" if hw_rate != target_rate else f"{hw_rate} Hz"
            ok_msg = f"[AudioManager] Input stream initialized successfully: {chosen_label} ({rate_desc})"
            fb_msg = f"[AudioManager] Requested input '{wanted}' unavailable — using system default: {chosen_label} ({rate_desc})"
        else:
            rate_desc = f"{target_rate} Hz -> {hw_rate} Hz" if hw_rate != target_rate else f"{hw_rate} Hz"
            ok_msg = f"[AudioManager] Output stream initialized successfully: {chosen_label} ({rate_desc})"
            fb_msg = f"[AudioManager] Requested output '{wanted}' unavailable — using system default: {chosen_label} ({rate_desc})"

        self._emit_event(
            f"{kind}_{reason}",
            prev_in,
            chosen_label if is_in else prev_in,
            prev_out,
            prev_out if is_in else chosen_label,
            "fallback_default" if using_fallback else "success",
            sample_rate=rate_desc,
            failure_reason=(f"Requested '{wanted}' unavailable; fell back to system default" if using_fallback else ""),
            console_line=fb_msg if using_fallback else ok_msg,
        )
        return not using_fallback if (not is_default_req and reason == "switch") else True

    def _open_input_locked(self, requested_name: str, reason: str = "switch") -> bool:
        return self._open_stream_locked("input", requested_name, reason=reason)

    def _open_output_locked(self, requested_name: str, reason: str = "switch") -> bool:
        return self._open_stream_locked("output", requested_name, reason=reason)

    # ── Safe Playback Write (with automatic disconnect recovery) ─────────────

    def write_output(self, pcm_24k_bytes: bytes) -> bool:
        """Write 24 kHz mono int16 PCM bytes to the active speaker stream."""
        if not pcm_24k_bytes:
            return True

        with self._io_lock:
            st = self._out_stream
            hw_rate = self._hw_output_rate

        if st is None:
            self._trigger_output_recovery("output stream missing")
            return False

        payload = pcm_24k_bytes
        if hw_rate != self._target_out_rate:
            try:
                import numpy as np

                pcm = np.frombuffer(pcm_24k_bytes, dtype=np.int16)
                payload = audio_devices.resample_pcm_int16(pcm, self._target_out_rate, hw_rate).tobytes()
            except Exception as exc:
                logger.warning("[AudioManager] Output resample error: %s", exc)
                return False

        try:
            with self._io_lock:
                if self._out_stream is not st or self._out_stream is None:
                    return False
                self._out_stream.write(payload)
            return True
        except Exception as exc:
            logger.warning("[AudioManager] Output write error (device may have disconnected): %s", exc)
            self._trigger_output_recovery(str(exc))
            return False

    def _trigger_output_recovery(self, reason: str) -> None:
        with self._state_lock:
            if self._recovering_output or self._shutdown_called:
                return
            self._recovering_output = True
            self._output_status = STATUS_SWITCHING
            self._switching_status = "Recovering output"
        self._notify_status()

        def _recover() -> None:
            try:
                with self._switch_lock:
                    if self._shutdown_called:
                        return
                    self._emit_event(
                        "output_recovery",
                        self._active_input_name,
                        self._active_input_name,
                        self._active_output_name,
                        audio_devices.DEFAULT_LABEL,
                        "recovering",
                        failure_reason=reason,
                    )
                    had_input = self._in_stream is not None
                    cur_in = self._preferred_input
                    self._close_output_locked()
                    if had_input:
                        self._close_input_locked()
                    audio_devices.invalidate_cache(reset_portaudio=True)
                    self._open_output_locked(self._preferred_output, reason="recovery")
                    if had_input:
                        self._open_input_locked(cur_in, reason="recovery")
                    self._update_bluetooth_presence()
                    with self._state_lock:
                        self._switching_status = "Idle"
                    self._notify_status()
            finally:
                with self._state_lock:
                    self._recovering_output = False

        threading.Thread(target=_recover, daemon=True, name="audio-output-recover").start()

    # ── Safe Full PortAudio Rescan ───────────────────────────────────────────

    def _rescan_and_reopen_locked(
        self,
        target_input: Optional[str],
        target_output: Optional[str],
        reason: str = "hotplug",
    ) -> Tuple[bool, bool]:
        """Close active streams first, safely reset PortAudio if idle, and reopen."""
        prev_in = self._active_input_name
        prev_out = self._active_output_name

        with self._state_lock:
            self._input_status = STATUS_SWITCHING
            self._output_status = STATUS_SWITCHING
            self._switching_status = f"Switching ({reason})"
        self._notify_status()

        print(f"[AudioManager] Input stream switching: {prev_in} -> {target_input or audio_devices.DEFAULT_LABEL}")
        print(f"[AudioManager] Output stream switching: {prev_out} -> {target_output or audio_devices.DEFAULT_LABEL}")

        self._close_input_locked()
        self._close_output_locked()

        audio_devices.invalidate_cache(reset_portaudio=True)
        audio_devices.list_devices("input")
        audio_devices.list_devices("output")

        out_ok = self._open_output_locked(target_output or "", reason=reason)
        in_ok = self._open_input_locked(target_input or "", reason=reason)

        self._update_bluetooth_presence()
        with self._state_lock:
            self._switching_status = "Idle"
        self._notify_status()

        if out_ok or in_ok:
            print("[AudioManager] Audio transition completed")
            self._log_ui(
                f"SYS: Audio active — Mic: '{self._active_input_name}' ({self._hw_input_rate} Hz), "
                f"Speaker: '{self._active_output_name}' ({self._hw_output_rate} Hz)."
            )
        return in_ok, out_ok

    # ── Hybrid Bluetooth Architecture API ────────────────────────────────────

    def validate_input_active(self, timeout_s: float = 0.8) -> bool:
        """Check whether input frames are flowing or the input stream reports active."""
        deadline = time.monotonic() + float(timeout_s)
        prev_ts = self._last_frame_received_ts
        while time.monotonic() < deadline:
            if self._in_stream is None:
                return False
            if self._last_frame_received_ts > prev_ts:
                return True
            time.sleep(0.03)
        return (self._last_frame_received_ts > prev_ts) or (
            self._in_stream is not None and getattr(self._in_stream, "active", False)
        )

    def wait_for_bluetooth_hfp_release(self, timeout_s: float = 2.0) -> bool:
        """Bounded wait after closing Bluetooth input for A2DP stereo restoration."""
        deadline = time.monotonic() + float(timeout_s)
        while time.monotonic() < deadline:
            stat = audio_devices.detect_a2dp_status(self._active_output_name, input_stream_open=False)
            if stat.get("a2dp_active", False):
                with self._state_lock:
                    self._a2dp_restored = True
                return True
            time.sleep(0.08)
        with self._state_lock:
            self._a2dp_restored = True
        return True

    def verify_and_recover_output(self, reason: str = "profile_switch") -> bool:
        """Reopen output stream if a Bluetooth profile switch disrupted it."""
        with self._io_lock:
            st = self._out_stream
            active = bool(st is not None and getattr(st, "active", False))
        if active:
            return True
        with self._switch_lock:
            print(f"[AudioManager] Output stream disrupted ({reason}) — re-opening output...")
            return self._open_output_locked(self._preferred_output or self._active_output_name, reason=reason)

    def switch_to_conversation_input(self, target_bt_mic: Optional[str] = None) -> Tuple[bool, str]:
        """Transition input stream to the Bluetooth microphone for active conversation."""
        with self._transition_lock:
            with self._state_lock:
                if (
                    self._active_input_role == "bluetooth"
                    and self._in_stream is not None
                    and getattr(self._in_stream, "active", False)
                ):
                    return True, self._active_input_name
                self._transition_state = "switching_to_conversation"
                self._switching_status = "Connecting Bluetooth mic..."
            self._notify_status()

            try:
                with self._switch_lock:
                    bt_dev = audio_devices.find_bluetooth_microphone(
                        target_bt_mic or self._bluetooth_mic_name or self._preferred_input
                    )
                    if not bt_dev:
                        print("[AudioManager] ⚠ Bluetooth microphone endpoint not found; keeping current input.")
                        if self._in_stream is None or not getattr(self._in_stream, "active", False):
                            self._open_input_locked(
                                self._builtin_mic_name or audio_devices.DEFAULT_LABEL, reason="hybrid_fallback"
                            )
                        with self._state_lock:
                            self._active_input_role = "builtin"
                            self._transition_state = "idle"
                            self._switching_status = "Idle"
                        self._notify_status()
                        return False, self._active_input_name

                    self._close_input_locked()
                    ok = self._open_input_locked(bt_dev, reason="hybrid_conversation")
                    if not ok:
                        print(f"[AudioManager] ⚠ Failed to open Bluetooth mic '{bt_dev}'; falling back to built-in mic.")
                        self._open_input_locked(
                            self._builtin_mic_name or audio_devices.DEFAULT_LABEL, reason="hybrid_fallback"
                        )
                        with self._state_lock:
                            self._active_input_role = "builtin"
                            self._transition_state = "idle"
                            self._switching_status = "Idle"
                        self._notify_status()
                        return False, self._active_input_name

                    self.validate_input_active(timeout_s=0.4)
                    self.verify_and_recover_output(reason="hybrid_conversation")

                    with self._state_lock:
                        self._active_input_role = "bluetooth"
                        self._transition_state = "idle"
                        self._switching_status = "Idle"
                    self._notify_status()
                    print(f"[AudioManager] 🎧 Conversation mode active: using Bluetooth mic '{self._active_input_name}'")
                    return True, self._active_input_name
            finally:
                with self._state_lock:
                    if self._transition_state != "idle":
                        self._transition_state = "idle"
                        self._switching_status = "Idle"
                        self._notify_status()

    def switch_to_sleep_input(self, target_builtin_mic: Optional[str] = None) -> Tuple[bool, str]:
        """Transition input stream to wake-word / built-in mic and restore A2DP stereo output."""
        with self._transition_lock:
            with self._state_lock:
                target_req = target_builtin_mic or self._wake_mic_name or self._builtin_mic_name
                matched_target = audio_devices.match_device_name(target_req, "input", refresh=False) if target_req else None
                if (
                    self._in_stream is not None
                    and getattr(self._in_stream, "active", False)
                    and (matched_target is None or self._active_input_name == matched_target)
                    and not target_builtin_mic
                ):
                    return True, self._active_input_name
                self._transition_state = "switching_to_sleep"
                self._switching_status = "Configuring wake-word mic..."
            self._notify_status()

            try:
                with self._switch_lock:
                    req_wake = target_builtin_mic or self._wake_mic_name or self._builtin_mic_name
                    builtin_dev = (
                        audio_devices.find_builtin_microphone(req_wake)
                        or (audio_devices.match_device_name(req_wake, "input", refresh=False) if req_wake else None)
                        or audio_devices.DEFAULT_LABEL
                    )
                    is_wake_bt = audio_devices.is_bluetooth_device(builtin_dev) if builtin_dev else False

                    if not is_wake_bt:
                        self._close_input_locked()
                        self.wait_for_bluetooth_hfp_release(timeout_s=1.0)
                        self.verify_and_recover_output(reason="hybrid_sleep")
                    elif (
                        self._in_stream is not None
                        and self._active_input_name == builtin_dev
                        and getattr(self._in_stream, "active", False)
                    ):
                        with self._state_lock:
                            self._active_input_role = "bluetooth"
                            self._transition_state = "idle"
                            self._switching_status = "Idle"
                        self._notify_status()
                        return True, self._active_input_name

                    ok = self._open_input_locked(builtin_dev, reason="hybrid_sleep")
                    self.validate_input_active(timeout_s=0.4)

                    with self._state_lock:
                        self._active_input_role = "bluetooth" if is_wake_bt else "builtin"
                        self._transition_state = "idle"
                        self._switching_status = "Idle"
                    self._notify_status()

                    status_msg = (
                        f"[AudioManager] 😴 Sleep mode active: Bluetooth mic released (stereo music restored). "
                        f"Wake-word listening on '{self._active_input_name}'"
                        if not is_wake_bt
                        else f"[AudioManager] 😴 Sleep mode active: Wake-word listening on Bluetooth mic '{self._active_input_name}'"
                    )
                    print(status_msg)
                    return ok, self._active_input_name
            finally:
                with self._state_lock:
                    if self._transition_state != "idle":
                        self._transition_state = "idle"
                        self._switching_status = "Idle"
                        self._notify_status()

    # ── Independent & Combined Device Switching API ──────────────────────────

    def _switch_device(
        self,
        kind: str,
        device_query: str,
        persist: bool = True,
        set_os_default: bool = False,
        rescan_if_missing: bool = True,
    ) -> Dict[str, Any]:
        is_in = kind == "input"
        nouns = ("microphone", "microphone") if is_in else ("speaker", "audio output")

        with self._switch_lock:
            prev_dev = self._active_input_name if is_in else self._active_output_name
            raw_q = (device_query or "").strip()

            with self._state_lock:
                if is_in:
                    self._input_status = STATUS_SWITCHING
                    self._switching_status = "Switching microphone"
                else:
                    self._output_status = STATUS_SWITCHING
                    self._switching_status = "Switching speakers"
            self._notify_status()

            matched = audio_devices.match_device_name(raw_q, kind, refresh=False)
            if matched is None and rescan_if_missing and raw_q:
                other_open = (self._out_stream is not None) if is_in else (self._in_stream is not None)
                cur_other = (self._preferred_output or self._active_output_name) if is_in else self._preferred_input
                self._close_stream_locked(kind)
                if other_open:
                    self._close_stream_locked("output" if is_in else "input")
                audio_devices.invalidate_cache(reset_portaudio=True)
                matched = audio_devices.match_device_name(raw_q, kind, refresh=False)
                if other_open:
                    self._open_stream_locked("output" if is_in else "input", cur_other, reason="reopen")

            if matched is None:
                cur_stream = self._in_stream if is_in else self._out_stream
                if cur_stream is None:
                    self._open_stream_locked(kind, self._preferred_input if is_in else self._preferred_output, reason="restore")
                with self._state_lock:
                    self._switching_status = "Idle"
                self._notify_status()
                active_now = self._active_input_name if is_in else self._active_output_name
                label = "Microphone" if is_in else "Speaker/output"
                return {
                    "success": False,
                    "verified": False,
                    "device": prev_dev,
                    "requested": raw_q,
                    "message": f"{label} '{raw_q}' is not available or could not be opened. Still using '{active_now}'.",
                }

            if set_os_default and matched:
                audio_devices.set_default_endpoint(matched, kind)

            ok = self._open_stream_locked(kind, matched, reason="switch")
            if not ok:
                with self._state_lock:
                    self._switching_status = "Idle"
                self._notify_status()
                active_now = self._active_input_name if is_in else self._active_output_name
                return {
                    "success": False,
                    "verified": False,
                    "device": active_now,
                    "requested": raw_q,
                    "message": (
                        f"Failed to open {nouns[0]} '{matched or audio_devices.DEFAULT_LABEL}'. "
                        f"Active {nouns[0]} is '{active_now}'."
                    ),
                }

            if is_in:
                self._preferred_input = matched
                if persist:
                    try:
                        from memory.config_manager import save_input_device, save_input_device_explicit

                        save_input_device(matched)
                        save_input_device_explicit(bool(matched and audio_devices.is_bluetooth_device(matched)))
                    except Exception as exc:
                        logger.warning("[AudioManager] Could not persist input device: %s", exc)

                # Switching from a BT mic back to built-in/wired mic -> reopen output for A2DP stereo
                if persist and prev_dev and audio_devices.is_bluetooth_device(prev_dev) and not audio_devices.is_bluetooth_device(matched):
                    if self._out_stream is not None:
                        cur_out = self._preferred_output or self._active_output_name
                        self._close_output_locked()
                        self._open_output_locked(cur_out, reason="restore_a2dp")
            else:
                self._preferred_output = matched
                if persist:
                    try:
                        from memory.config_manager import save_output_device

                        save_output_device(matched)
                    except Exception as exc:
                        logger.warning("[AudioManager] Could not persist output device: %s", exc)

            self._update_bluetooth_presence()
            with self._state_lock:
                self._switching_status = "Idle"
            self._notify_status()

            active_now = self._active_input_name if is_in else self._active_output_name
            rate_now = self._hw_input_rate if is_in else self._hw_output_rate
            status_now = self._input_status if is_in else self._output_status
            return {
                "success": True,
                "verified": True,
                "device": active_now,
                "sample_rate": rate_now,
                "status": status_now,
                "message": f"Switched {nouns[1]} to '{active_now}' ({rate_now} Hz).",
            }

    def switch_input(
        self,
        device_query: str,
        persist: bool = True,
        set_os_default: bool = False,
        rescan_if_missing: bool = True,
    ) -> Dict[str, Any]:
        """Validate, switch, verify, and optionally persist the microphone device."""
        return self._switch_device(
            "input",
            device_query,
            persist=persist,
            set_os_default=set_os_default,
            rescan_if_missing=rescan_if_missing,
        )

    def switch_output(
        self,
        device_query: str,
        persist: bool = True,
        set_os_default: bool = False,
        rescan_if_missing: bool = True,
    ) -> Dict[str, Any]:
        """Validate, switch, verify, and optionally persist the speaker/output device."""
        return self._switch_device(
            "output",
            device_query,
            persist=persist,
            set_os_default=set_os_default,
            rescan_if_missing=rescan_if_missing,
        )

    def switch_devices(
        self,
        input_query: Optional[str] = None,
        output_query: Optional[str] = None,
        persist: bool = True,
        set_os_default: bool = False,
    ) -> Dict[str, Any]:
        """Switch input, output, or both devices cleanly in a single serialized transaction."""
        with self._switch_lock:
            out_res = (
                self.switch_output(output_query, persist=persist, set_os_default=set_os_default)
                if output_query is not None
                else None
            )
            in_res = (
                self.switch_input(input_query, persist=persist, set_os_default=set_os_default)
                if input_query is not None
                else None
            )
            ok = all(r["success"] for r in (out_res, in_res) if r is not None)
            return {
                "success": ok,
                "verified": ok,
                "input": in_res,
                "output": out_res,
                "status": self.get_status(),
            }

    def reset_to_default(self, persist: bool = True) -> Dict[str, Any]:
        """Reset both input and output devices to Windows system defaults."""
        return self.switch_devices(
            input_query=audio_devices.DEFAULT_VALUE,
            output_query=audio_devices.DEFAULT_VALUE,
            persist=persist,
        )

    def apply_saved_preferences(self) -> Dict[str, Any]:
        """Re-read saved device preferences and hot-switch streams in-place."""
        from memory.config_manager import (
            get_conversation_microphone,
            get_input_device,
            get_output_device,
            get_wake_microphone,
        )

        self._wake_mic_name = get_wake_microphone().strip()
        conv_mic = get_conversation_microphone().strip() or get_input_device().strip()
        return self.switch_devices(
            input_query=conv_mic,
            output_query=get_output_device(),
            persist=False,
        )

    # ── Continuous Windows Audio & Bluetooth Monitoring ──────────────────────

    def _refresh_endpoint_baseline(self) -> None:
        self._last_default_out = audio_devices.get_current_default_endpoint("output")
        self._last_default_in = audio_devices.get_current_default_endpoint("input")
        self._last_snapshot = audio_devices.get_connected_endpoints_snapshot()

    def _update_bluetooth_presence(self) -> None:
        bt_dev = ""
        bt_active = False

        if audio_devices.is_bluetooth_device(self._active_output_name):
            bt_active = True
            bt_dev = self._active_output_name
        elif audio_devices.is_bluetooth_device(self._active_input_name):
            bt_active = True
            bt_dev = self._active_input_name
        else:
            for item in self._last_snapshot:
                if not item.startswith("{") and audio_devices.is_bluetooth_device(item):
                    bt_active = True
                    bt_dev = item
                    break

        with self._state_lock:
            self._bluetooth_connected = bt_active
            self._bluetooth_device = bt_dev

    def start_monitor(self) -> None:
        """Start the single background Windows audio/Bluetooth monitoring thread."""
        with self._state_lock:
            if self._monitor_thread is not None and self._monitor_thread.is_alive():
                return
            self._stop_event.clear()
            self._monitor_thread = threading.Thread(
                target=self._monitor_loop,
                daemon=True,
                name="audio-device-monitor",
            )
            self._monitor_thread.start()

    def stop_monitor(self) -> None:
        """Stop the background audio monitor thread cleanly."""
        self._stop_event.set()
        t = self._monitor_thread
        self._monitor_thread = None
        if t is not None and t.is_alive() and t is not threading.current_thread():
            t.join(timeout=2.0)

    def _monitor_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._poll_device_changes_once()
            except Exception as exc:
                logger.warning("[AudioManager] Monitor tick error: %s", exc)
            self._stop_event.wait(self._poll_interval_s)

    def _poll_device_changes_once(self) -> bool:
        """Check for OS default or hotplug changes. Returns True if a switch ran."""
        cur_out = audio_devices.get_current_default_endpoint("output")
        cur_in = audio_devices.get_current_default_endpoint("input")
        cur_snap = audio_devices.get_connected_endpoints_snapshot()

        added = cur_snap - self._last_snapshot if self._last_snapshot else set()
        removed = self._last_snapshot - cur_snap if self._last_snapshot else set()

        default_out_changed = bool(cur_out[0] and self._last_default_out[0] and cur_out[0] != self._last_default_out[0])
        default_in_changed = bool(cur_in[0] and self._last_default_in[0] and cur_in[0] != self._last_default_in[0])

        added_names = [item for item in added if not item.startswith("{")]
        removed_names = [item for item in removed if not item.startswith("{")]
        bt_added = [n for n in added_names if audio_devices.is_bluetooth_device(n)]
        bt_removed = [n for n in removed_names if audio_devices.is_bluetooth_device(n)]

        def _matches_any(target: str, items: list[str]) -> bool:
            if not target or not items:
                return False
            tf = audio_devices._fold(target)
            return any(tf in audio_devices._fold(x) for x in items)

        pref_out_reappeared = _matches_any(self._preferred_output, added_names)
        pref_in_reappeared = _matches_any(self._preferred_input, added_names)
        active_out_removed = _matches_any(self._active_output_name, removed_names)
        active_in_removed = _matches_any(self._active_input_name, removed_names)

        self._last_default_out = cur_out
        self._last_default_in = cur_in
        self._last_snapshot = cur_snap

        if not (
            default_out_changed
            or default_in_changed
            or bt_added
            or bt_removed
            or pref_out_reappeared
            or pref_in_reappeared
            or active_out_removed
            or active_in_removed
        ):
            return False

        if bt_added:
            print(f"[AudioManager] Bluetooth device detected: {bt_added[0]}")
            self._log_ui(f"SYS: Bluetooth device detected: {bt_added[0]}")
        elif bt_removed:
            print(f"[AudioManager] Bluetooth device disconnected: {bt_removed[0]}")
            self._log_ui(f"SYS: Bluetooth device disconnected: {bt_removed[0]} — falling back to default audio.")

        if (bt_added or bt_removed) and self._bt_settle_s > 0:
            if self._stop_event.wait(self._bt_settle_s):
                return False

        with self._switch_lock:
            if self._shutdown_called:
                return False

            target_out = self._preferred_output
            target_in = self._preferred_input

            if bt_added and not target_out:
                target_out = cur_out[1] or bt_added[0]

            if bt_added or (default_in_changed and cur_in[1] and audio_devices.is_bluetooth_device(cur_in[1])):
                try:
                    import memory.config_manager as _cm

                    choice = audio_devices.resolve_input_device(_cm)
                    if choice.device:
                        target_in = choice.device
                except Exception:
                    if not target_in:
                        target_in = audio_devices.find_builtin_mic() or cur_in[1] or ""

            reason = (
                "bluetooth_connect"
                if bt_added
                else "bluetooth_disconnect"
                if bt_removed
                else "preferred_restored"
                if (pref_out_reappeared or pref_in_reappeared)
                else "default_changed"
            )
            self._rescan_and_reopen_locked(target_in, target_out, reason=reason)
            return True

    # ── Clean Shutdown ───────────────────────────────────────────────────────

    def shutdown(self) -> None:
        """Stop monitoring and cleanly close all active audio streams."""
        with self._switch_lock:
            self._shutdown_called = True
        self.stop_monitor()
        with self._switch_lock:
            self._close_input_locked()
            self._close_output_locked()
            with self._state_lock:
                self._input_status = STATUS_DISCONNECTED
                self._output_status = STATUS_DISCONNECTED
                self._init_status = STATUS_DISCONNECTED
                self._switching_status = "Idle"
                self._initialized = False
        self._notify_status()
        print("[AudioManager] Shutdown complete — all audio streams closed.")
