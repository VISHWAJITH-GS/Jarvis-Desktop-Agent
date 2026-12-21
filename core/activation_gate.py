"""
core/activation_gate.py — Deterministic application-level activation gate for Gemini Live.

Accumulates Gemini Live's `input_audio_transcription` fragments, validates whether
the utterance begins with the standalone word "Jarvis" (case-insensitive), buffers
model audio/text until validated, blocks unauthorized tool calls, and resets at
every turn boundary so authorization never leaks across turns.
"""

from __future__ import annotations

from difflib import SequenceMatcher
import enum
import logging
import os
import re
from typing import Any, Callable

logger = logging.getLogger("jarvis.activation_gate")

# Standalone "jarvis" (plus close ASR phonetic variants from Gemini's input
# transcription) at the start of an utterance, ignoring leading punctuation.
_JARVIS_VARIANTS = (
    "jarvis",
    "javis",
    "javish",
    "jarvish",
    "jarves",
    "jarvus",
    "jarvez",
    "jarvice",
    "jarbis",
    "jervis",
    "gervis",
    "garvis",
    "chavis",
    "javed",
    "javid",
    "jales",
    "jalesh",
    "llaves",
    "charvis",
    "charves",
    "ja vis",
    "ja rvis",
    "जार्विस",
    "जारविस",
    "जार्विश",
    "जार्वेस",
    "जालेश",
    "जालेस",
    "जालिस",
    "चार्विस",
    "चार्वेस",
    "चारविस",
    "चार विस",
    "चार विश",
    "चार वेस",
    "चार वेज",
)
_JARVIS_PREFIX_RE = re.compile(
    r"^[\s\"'.,!?;:\-–—]*(?:" + "|".join(_JARVIS_VARIANTS) + r")(?=$|[\s.,!?;:\-–—\"'])",
    re.IGNORECASE,
)
_LEADING_TRIM_RE = re.compile(r"^[\s\"'.,!?;:\-–—]+")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b-\x1f]")
_GREETING_PREFIXES = ("hey", "ok", "okay", "hi", "yo", "hello")
_GREETING_PREFIX_RE = re.compile(
    r"^[\s\"'.,!?;:\-–—]*(?:" + "|".join(_GREETING_PREFIXES) + r")(?=$|[\s.,!?;:\-–—\"'])[\s\"'.,!?;:\-–—]*",
    re.IGNORECASE,
)
_FIRST_WORD_RE = re.compile(r"^([^\s.,!?;:\-–—\"']+)(.*)$", re.DOTALL)


def _get_wake_threshold() -> float:
    raw_env = os.environ.get("JARVIS_WAKE_THRESHOLD")
    if raw_env is not None and str(raw_env).strip():
        try:
            return max(0.5, min(1.0, float(raw_env)))
        except ValueError:
            pass
    try:
        from memory.config_manager import get_wake_similarity_threshold

        return max(0.5, min(1.0, float(get_wake_similarity_threshold())))
    except Exception:
        return 0.55


def wake_similarity_score(word: str) -> float:
    """Return similarity score (0.0-1.0) of *word* against 'jarvis' and known variants."""
    w = (word or "").strip().lower()
    if not w:
        return 0.0
    if w in _JARVIS_VARIANTS:
        return 1.0
    if len(w) < 4:
        return 0.0
    return max(SequenceMatcher(None, w, v).ratio() for v in _JARVIS_VARIANTS)


class GateState(enum.Enum):
    PENDING = "pending"
    AUTHORIZED = "authorized"
    REJECTED = "rejected"


def _strip_ctrl(text: str) -> str:
    return _CTRL_RE.sub("", text or "")


def combine_fragments(fragments: list[str]) -> str:
    """Combine raw transcription fragments while preserving word boundaries."""
    if not fragments:
        return ""
    # If all fragments were pre-stripped (no leading/trailing whitespace on any),
    # check if they look like whole words vs subword pieces.
    # Gemini Live typically sends leading spaces on new words (e.g. " open"),
    # and no leading space on subword continuations (e.g. "Jar", "vis").
    raw = "".join(fragments).strip()
    return raw


def _strip_optional_greeting(text: str) -> str:
    """Strip one leading greeting word (e.g. 'Hey', 'Okay') if followed by more text."""
    cleaned = _LEADING_TRIM_RE.sub("", text or "")
    m = _GREETING_PREFIX_RE.match(cleaned)
    if m and m.end() < len(cleaned):
        return cleaned[m.end() :]
    return cleaned


def matches_jarvis_prefix(text: str) -> bool:
    """Return True iff *text* begins with 'Jarvis' (optionally after a short greeting) or a close fuzzy match."""
    if not text:
        return False
    candidate = _strip_optional_greeting(text)
    if _JARVIS_PREFIX_RE.match(candidate):
        return True
    m = _FIRST_WORD_RE.match(candidate)
    if not m:
        return False
    return wake_similarity_score(m.group(1)) >= _get_wake_threshold()


def strip_jarvis_prefix(text: str) -> str:
    """Strip a leading greeting + Jarvis/ASR-variant prefix and punctuation, returning the remainder."""
    if not text:
        return ""
    candidate = _strip_optional_greeting(text)
    m = _JARVIS_PREFIX_RE.match(candidate)
    if m:
        return _LEADING_TRIM_RE.sub("", candidate[m.end() :]).strip()
    wm = _FIRST_WORD_RE.match(candidate)
    if wm and wake_similarity_score(wm.group(1)) >= _get_wake_threshold():
        return _LEADING_TRIM_RE.sub("", wm.group(2)).strip()
    return text.strip()


def _could_still_match_jarvis(text: str) -> bool:
    """Return True if *text* could still become a valid greeting + 'Jarvis' prefix."""
    cleaned = _LEADING_TRIM_RE.sub("", text or "").lower()
    if not cleaned:
        return True
    # If still inside the first word (no whitespace/punctuation boundary yet)
    if not re.search(r"[\s.,!?;:\-–—\"']", cleaned):
        if any(g.startswith(cleaned) for g in _GREETING_PREFIXES):
            return True
        if any(v.startswith(cleaned) for v in _JARVIS_VARIANTS):
            return True
        # Allow short in-progress words to finish before fuzzy scoring
        return len(cleaned) <= 7
    # If first word was a greeting, check the second word
    after_greeting = _strip_optional_greeting(cleaned)
    if after_greeting != cleaned:
        if not after_greeting:
            return True
        if not re.search(r"[\s.,!?;:\-–—\"']", after_greeting):
            return len(after_greeting) <= 7 or any(v.startswith(after_greeting) for v in _JARVIS_VARIANTS)
    return matches_jarvis_prefix(cleaned)


class TurnActivationGate:
    """Per-turn deterministic activation gate for Gemini Live."""

    def __init__(self, log_fn: Callable[[str], None] | None = None) -> None:
        self._log = log_fn or (lambda msg: print(msg))
        self.state: GateState = GateState.PENDING
        self.system_authorized: bool = False
        self.system_reason: str = ""
        self._fragments: list[str] = []
        self._buffered_audio: list[Any] = []
        self._buffered_out_text: list[str] = []
        self._decision_logged: bool = False

    @property
    def is_authorized(self) -> bool:
        return self.state == GateState.AUTHORIZED or self.system_authorized

    @property
    def is_rejected(self) -> bool:
        return self.state == GateState.REJECTED and not self.system_authorized

    @property
    def is_pending(self) -> bool:
        return self.state == GateState.PENDING and not self.system_authorized

    @property
    def transcript(self) -> str:
        return combine_fragments(self._fragments)

    def authorize_system_turn(self, reason: str = "system") -> None:
        """Explicitly authorize the current/next turn (startup greeting, typed chat, tool response)."""
        self.system_authorized = True
        self.system_reason = reason
        self.state = GateState.AUTHORIZED
        if not self._decision_logged:
            self._decision_logged = True
            self._log(f"[ActivationGate] ACCEPTED (system={reason})")

    def feed_input_fragment(
        self,
        raw_text: str,
        is_self_voice: bool = False,
        confirm_check: Callable[[str], bool] | None = None,
    ) -> GateState:
        """Accumulate an input_transcription fragment and update gate state."""
        cleaned = _strip_ctrl(raw_text)
        if not cleaned or not cleaned.strip():
            return self.state

        if is_self_voice:
            # Never allow JARVIS's own echoed voice to activate a turn.
            if not self.system_authorized and self.state == GateState.PENDING:
                self.state = GateState.REJECTED
                if not self._decision_logged:
                    self._decision_logged = True
                    self._log("[ActivationGate] REJECTED (self-voice/echo filtered)")
            return self.state

        self._fragments.append(cleaned)
        if self.system_authorized or self.state != GateState.PENDING:
            return self.state

        full = self.transcript
        if confirm_check is not None:
            cand = strip_jarvis_prefix(full)
            if cand and confirm_check(cand):
                self.state = GateState.AUTHORIZED
                if not self._decision_logged:
                    self._decision_logged = True
                    self._log(f"[ActivationGate] ACCEPTED (confirmation, chars={len(full)})")
                return self.state
            # Keep pending while typing/speaking a prefix of 'confirm'/'cancel'/'yes'/'no'
            low_cand = cand.lower()
            if low_cand and any(w.startswith(low_cand) for w in ("confirm", "cancel", "yes", "no", "drop", "okay", "proceed")):
                return self.state
        # Check if we already have a standalone "Jarvis" followed by a boundary
        # (space or punctuation). If the text is just "Jarvis" with no trailing
        # boundary yet, wait for either a boundary or finalize_utterance().
        if matches_jarvis_prefix(full):
            stripped = _LEADING_TRIM_RE.sub("", full).lower()
            if not any(v == stripped for v in _JARVIS_VARIANTS):
                self.state = GateState.AUTHORIZED
                if not self._decision_logged:
                    self._decision_logged = True
                    _dbg = f" first={_LEADING_TRIM_RE.sub('', full).split()[0]!r}" if (os.environ.get("JARVIS_GATE_DEBUG") == "1" and full.strip()) else ""
                    self._log(f"[ActivationGate] ACCEPTED (prefix='Jarvis', chars={len(full)}{_dbg})")
                return self.state
            return self.state

        # Also handle pre-stripped word-tokenized fragments like ["Jarvis", "open"]
        if len(self._fragments) >= 2 and matches_jarvis_prefix(self._fragments[0].strip()):
            self.state = GateState.AUTHORIZED
            if not self._decision_logged:
                self._decision_logged = True
                self._log(f"[ActivationGate] ACCEPTED (prefix='Jarvis', fragments={len(self._fragments)})")
            return self.state

        if not _could_still_match_jarvis(full):
            self.state = GateState.REJECTED
            if not self._decision_logged:
                self._decision_logged = True
                _dbg = f" first={_LEADING_TRIM_RE.sub('', full).split()[0]!r}" if (os.environ.get("JARVIS_GATE_DEBUG") == "1" and full.strip()) else ""
                self._log(f"[ActivationGate] REJECTED (missing 'Jarvis' prefix, chars={len(full)}{_dbg})")
            # Discard any buffered unauthorized output immediately
            self._buffered_audio.clear()
            self._buffered_out_text.clear()

        return self.state

    def finalize_utterance(self) -> GateState:
        """Evaluate accumulated transcript at turn_complete."""
        if self.system_authorized:
            self.state = GateState.AUTHORIZED
            return self.state

        if self.state == GateState.AUTHORIZED:
            return self.state

        full = self.transcript
        if matches_jarvis_prefix(full) or (
            len(self._fragments) >= 1 and matches_jarvis_prefix(self._fragments[0].strip())
        ):
            self.state = GateState.AUTHORIZED
            if not self._decision_logged:
                self._decision_logged = True
                self._log(f"[ActivationGate] ACCEPTED (prefix='Jarvis', chars={len(full)})")
            return self.state

        self.state = GateState.REJECTED
        if not self._decision_logged:
            self._decision_logged = True
            _dbg = f" first={_LEADING_TRIM_RE.sub('', full).split()[0]!r}" if (os.environ.get("JARVIS_GATE_DEBUG") == "1" and full.strip()) else ""
            self._log(
                f"[ActivationGate] REJECTED (missing 'Jarvis' prefix at turn_complete, chars={len(full)}{_dbg})"
            )
        self._buffered_audio.clear()
        self._buffered_out_text.clear()
        return self.state

    def buffer_audio(self, item: Any) -> None:
        """Buffer an audio item while the turn is PENDING."""
        if self.is_pending:
            self._buffered_audio.append(item)

    def buffer_out_text(self, text: str) -> None:
        """Buffer an output transcription fragment while the turn is PENDING."""
        if self.is_pending and text:
            self._buffered_out_text.append(text)

    def drain_buffered_audio(self) -> list[Any]:
        """Return and clear buffered audio items once authorized."""
        items = list(self._buffered_audio)
        self._buffered_audio.clear()
        return items

    def drain_buffered_out_text(self) -> list[str]:
        """Return and clear buffered output text fragments once authorized."""
        items = list(self._buffered_out_text)
        self._buffered_out_text.clear()
        return items

    def reset(self, reason: str = "turn_complete") -> None:
        """Reset all per-turn state so authorization never leaks between turns."""
        self.state = GateState.PENDING
        self.system_authorized = False
        self.system_reason = ""
        self._fragments.clear()
        self._buffered_audio.clear()
        self._buffered_out_text.clear()
        self._decision_logged = False
