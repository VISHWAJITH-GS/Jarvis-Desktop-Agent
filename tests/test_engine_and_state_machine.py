"""Tests for Engine protocol, Capabilities, and SessionState machine."""

from __future__ import annotations

import pytest

from core.domain.engine import (
    Capabilities,
    IllegalTransitionError,
    SessionState,
    transition_state,
)


def test_valid_session_transitions():
    s = SessionState.IDLE
    s = transition_state(s, SessionState.LISTENING)
    s = transition_state(s, SessionState.THINKING)
    s = transition_state(s, SessionState.ACTING)
    s = transition_state(s, SessionState.VERIFYING)
    s = transition_state(s, SessionState.SPEAKING)
    s = transition_state(s, SessionState.IDLE)
    assert s == SessionState.IDLE


def test_illegal_session_transition_raises():
    with pytest.raises(IllegalTransitionError, match="sleeping -> acting"):
        transition_state(SessionState.SLEEPING, SessionState.ACTING)


def test_capabilities_defaults():
    caps = Capabilities()
    assert caps.vision is False
    assert caps.tools is False
