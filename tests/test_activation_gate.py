"""Regression tests for core.activation_gate and LiveAudioMixin activation gating."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from core.activation_gate import GateState, TurnActivationGate, matches_jarvis_prefix
from core.session_audio import LiveAudioMixin
from core.tool_dispatcher import ToolDispatcher


# ---------------------------------------------------------------------------
# Unit tests for TurnActivationGate & prefix matching
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "text,expected",
    [
        ("Jarvis", True),
        ("jarvis", True),
        ("JARVIS, how are you?", True),
        ("  \"Jarvis, open Chrome\"", True),
        ("Jarvis! what's the time", True),
        ("Javis, open Chrome", True),
        ("Jarvish, how are you?", True),
        ("Jarves", True),
        ("Jervis, open Chrome", True),
        ("Gervis", True),
        ("Javed, open Chrome", True),
        ("llaves", True),
        ("ja vis", True),
        ("चार विस", True),
        ("जार्विस", True),
        ("जालेश", True),
        ("Jales", True),
        ("Hello", False),
        ("Hello hello", False),
        ("How are you?", False),
        ("Open Chrome", False),
        ("Hey Jarvis", False),
        ("Can you ask Jarvis about this?", False),
        ("Jarvison", False),
        ("", False),
    ],
)
def test_matches_jarvis_prefix(text: str, expected: bool):
    assert matches_jarvis_prefix(text) is expected


def test_fragmented_jarvis_transcript_authorizes():
    logs: list[str] = []
    gate = TurnActivationGate(log_fn=logs.append)
    assert gate.feed_input_fragment("Jar") == GateState.PENDING
    assert gate.feed_input_fragment("vis") == GateState.PENDING
    assert gate.feed_input_fragment(", open") == GateState.AUTHORIZED
    assert gate.is_authorized
    assert any("ACCEPTED" in m for m in logs)


def test_standalone_jarvis_authorizes_on_turn_complete():
    gate = TurnActivationGate(log_fn=lambda _: None)
    assert gate.feed_input_fragment("Jar") == GateState.PENDING
    assert gate.feed_input_fragment("vis") == GateState.PENDING
    assert gate.finalize_utterance() == GateState.AUTHORIZED


def test_fragmented_hello_rejects_and_discards_buffers():
    logs: list[str] = []
    gate = TurnActivationGate(log_fn=logs.append)
    gate.buffer_audio(b"\x01\x02")
    gate.buffer_out_text("Hi there!")
    assert gate.feed_input_fragment("Hel") == GateState.REJECTED
    assert gate.feed_input_fragment("lo") == GateState.REJECTED
    assert gate.finalize_utterance() == GateState.REJECTED
    assert gate.drain_buffered_audio() == []
    assert gate.drain_buffered_out_text() == []
    assert any("REJECTED" in m for m in logs)
    assert not any("Hello" in m for m in logs)


def test_self_voice_cannot_activate():
    gate = TurnActivationGate(log_fn=lambda _: None)
    gate.feed_input_fragment("Jarvis, open Chrome", is_self_voice=True)
    assert gate.is_rejected
    assert not gate.is_authorized


# ---------------------------------------------------------------------------
# Integration tests with LiveAudioMixin._receive_audio & ToolDispatcher
# ---------------------------------------------------------------------------


def _make_response(
    *,
    data: bytes | None = None,
    in_text: str | None = None,
    out_text: str | None = None,
    turn_complete: bool = False,
    interrupted: bool = False,
    tool_calls: list | None = None,
):
    sc = None
    if any(x is not None for x in (in_text, out_text)) or turn_complete or interrupted:
        sc = SimpleNamespace(
            input_transcription=SimpleNamespace(text=in_text) if in_text is not None else None,
            output_transcription=SimpleNamespace(text=out_text) if out_text is not None else None,
            turn_complete=turn_complete,
            interrupted=interrupted,
        )
    tc = SimpleNamespace(function_calls=tool_calls) if tool_calls is not None else None
    return SimpleNamespace(
        data=data,
        server_content=sc,
        tool_call=tc,
        session_resumption_update=None,
        go_away=None,
    )


class _DummyVisemes:
    def __init__(self):
        self.fed: list[str] = []
        self.reset_count = 0

    def feed_text(self, txt: str):
        self.fed.append(txt)

    def reset(self):
        self.reset_count += 1


class _DummyUI:
    def __init__(self):
        self.logs: list[str] = []
        self.streamed_user: list[str] = []
        self.streamed_reply: list[str] = []
        self.muted = False

    def write_log(self, msg: str):
        self.logs.append(msg)

    def stream_user_text(self, txt: str):
        self.streamed_user.append(txt)

    def stream_reply_text(self, txt: str):
        self.streamed_reply.append(txt)

    def set_state(self, _state: str):
        pass


class _DummySession:
    def __init__(self, batches: list[list]):
        self._batches = list(batches)
        self.tool_responses: list = []

    async def receive(self):
        if not self._batches:
            raise asyncio.CancelledError()
        batch = self._batches.pop(0)
        for item in batch:
            yield item

    async def send_tool_response(self, function_responses):
        self.tool_responses.extend(function_responses)


class _Harness(LiveAudioMixin):
    def __init__(self, batches: list[list]):
        self.session = _DummySession(batches)
        self.audio_in_queue = asyncio.Queue()
        self._turn_done_event = asyncio.Event()
        self._interrupted = False
        self._tail_until = 0.0
        self._visemes = _DummyVisemes()
        self.ui = _DummyUI()
        self._session_log: list[str] = []
        self._last_out_logged = ""
        self._asst_name = "JARVIS"
        self._dashboard = None
        self._activation_gate = TurnActivationGate(log_fn=lambda _: None)
        self.executed_tools: list[str] = []

    def _clear_stall(self):
        pass

    def _record_activity(self):
        pass

    async def _flush_pending_vision(self):
        pass

    async def _execute_tool(self, fc):
        self.executed_tools.append(fc.name)
        return SimpleNamespace(id=fc.id, name=fc.name, response={"result": "ok"})


def _run_receive(harness: _Harness):
    async def _go():
        with pytest.raises(asyncio.CancelledError):
            await harness._receive_audio()

    asyncio.run(_go())


def test_unauthorized_audio_and_text_discarded():
    # "Hello" arrives after model already started generating audio/text
    turn = [
        _make_response(data=b"\x10\x20" * 100, out_text="Hello there!"),
        _make_response(in_text="Hello", turn_complete=True),
    ]
    h = _Harness([turn])
    _run_receive(h)

    assert h.audio_in_queue.empty()
    assert not any("Hello there!" in m for m in h.ui.logs)
    assert not any("Hello" in m for m in h.ui.logs)


def test_early_and_unauthorized_tool_calls_blocked_without_breaking_session():
    fc = SimpleNamespace(id="call-1", name="open_app", args={"name": "Chrome"})
    turn = [
        _make_response(in_text="Open"),
        _make_response(tool_calls=[fc]),
        _make_response(in_text=" Chrome", data=b"\x01\x02" * 50, out_text="Opening Chrome", turn_complete=True),
    ]
    h = _Harness([turn])
    _run_receive(h)

    assert h.executed_tools == []
    assert len(h.session.tool_responses) == 1
    assert h.session.tool_responses[0].response["status"] == "blocked"
    assert h.audio_in_queue.empty()


def test_consecutive_turns_do_not_leak_authorization():
    fc = SimpleNamespace(id="call-2", name="open_app", args={"name": "Chrome"})
    turn1 = [
        _make_response(in_text="Jar"),
        _make_response(in_text="vis, open Chrome", data=b"\x01\x02" * 50),
        _make_response(tool_calls=[fc]),
        _make_response(data=b"\x03\x04" * 50, out_text="Opened Chrome.", turn_complete=True),
    ]
    turn2 = [
        _make_response(in_text="Hello hello", data=b"\x05\x06" * 50, out_text="Hi!", turn_complete=True),
    ]
    h = _Harness([turn1, turn2])
    _run_receive(h)

    assert h.executed_tools == ["open_app"]
    # Only turn1's audio (2 chunks) should be queued; turn2's audio must be discarded
    queued = []
    while not h.audio_in_queue.empty():
        queued.append(h.audio_in_queue.get_nowait())
    assert len(queued) == 2
    assert any("Opened Chrome." in m for m in h.ui.logs)
    assert not any("Hi!" in m for m in h.ui.logs)


def test_startup_greeting_explicitly_authorized():
    h = _Harness(
        [
            [
                _make_response(data=b"\x07\x08" * 50, out_text="Good afternoon, sir!", turn_complete=True),
            ],
            [
                _make_response(in_text="How are you?", data=b"\x09\x0a" * 50, out_text="I'm good.", turn_complete=True),
            ],
        ]
    )
    h._activation_gate.authorize_system_turn("client_content")
    # Note: _receive_audio resets gate on recv_start; simulate mid-session send_client_content
    # by testing gate directly + turn boundary reset.
    assert h._activation_gate.is_authorized
    h._activation_gate.reset("turn_complete")
    assert not h._activation_gate.is_authorized

    _run_receive(h)
    # Without explicit system authorization on turn 2, "How are you?" is rejected
    assert h.audio_in_queue.empty()


def test_interruption_resets_gate_and_discards_buffered():
    turn1 = [
        _make_response(data=b"\x01\x02" * 50, out_text="Partial"),
        _make_response(interrupted=True),
    ]
    turn2 = [
        _make_response(in_text="Hello", data=b"\x03\x04" * 50, out_text="Nope", turn_complete=True),
    ]
    h = _Harness([turn1, turn2])
    _run_receive(h)

    assert h.audio_in_queue.empty()
    assert h._activation_gate.is_pending


def test_tool_dispatcher_blocks_when_gate_unauthorized():
    dispatcher = ToolDispatcher()
    live = SimpleNamespace(
        _activation_gate=TurnActivationGate(log_fn=lambda _: None),
        ui=None,
        _record_activity=lambda: None,
    )
    fc = SimpleNamespace(id="fc-9", name="open_app", args={"name": "Chrome"})
    res = asyncio.run(dispatcher.execute_tool(live, fc))
    assert res.response["status"] == "blocked"


def test_strip_jarvis_prefix_for_confirmations():
    from core.activation_gate import strip_jarvis_prefix
    from core.confirm import matches_confirm

    assert strip_jarvis_prefix("Javed confirm") == "confirm"
    assert strip_jarvis_prefix("Jarvis, confirm") == "confirm"
    assert matches_confirm(strip_jarvis_prefix("Javed confirm")) is True
    assert matches_confirm("confirm") is True


@pytest.mark.parametrize("word", ["confirm", "Confirm", "yes", "no", "drop"])
def test_confirmation_words_accepted_without_jarvis_when_pending(word: str):
    from core.confirm import matches_cancel, matches_confirm

    gate = TurnActivationGate(log_fn=lambda _: None)
    state = gate.feed_input_fragment(
        word,
        confirm_check=lambda c: matches_confirm(c) or matches_cancel(c),
    )
    assert state == GateState.AUTHORIZED
    assert gate.is_authorized
