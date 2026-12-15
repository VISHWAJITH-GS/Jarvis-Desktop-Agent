"""
core/confirm.py — Centralized Confirmation Manager, PendingAction Store & Execution Gate.

THE DESIGN
    The confirmation token is issued by the interface/user, never by the model:
      1. ActionExecutionGuard / messaging tools park any confirmation-required action with PendingAction.
      2. The UI receives a banner with CONFIRM / CANCEL and the assistant speaks the
         prompt directly to the user.
      3. User utterances are intercepted in code BEFORE the model sees them:
         - A match in the confirm set executes the saved params exactly once.
         - A match in the cancel set discards them.
         - Both sets support multiple languages (the system is language-agnostic).
      4. Execution is strictly idempotent: keyed by pending id, marked executed on
         first run, and duplicates are rejected.
      5. Expired actions (>60s) ask for confirmation again; confirm with no pending action
         asks what to confirm.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Dict, Optional, Tuple

from core import outcome
from core.risk_tiers import RiskTier, parse_tier

# A pending confirmation expires after this long (default 60 seconds).
TIMEOUT_SECONDS = 60.0
# WhatsApp draft confirmations allow a longer window for reading back & revising.
DRAFT_TIMEOUT_SECONDS = 120.0



# ── Multilingual Confirmation & Cancellation Lexicons ─────────────────────────

CONFIRM_WORDS_BY_LANG: dict[str, set[str]] = {
    # English
    "en": {
        "confirm", "confirmed", "yes", "yeah", "yep", "yup", "sure", "send", "send it",
        "go ahead", "do it", "proceed", "approved", "approve", "okay", "ok", "please do",
        "execute", "alright", "fine", "positive",
    },
    # Spanish
    "es": {
        "confirmar", "confirmado", "sí", "si", "adelante", "hazlo", "proceder", "enviar",
        "claro", "dale", "de acuerdo",
    },
    # French
    "fr": {
        "confirmer", "confirmé", "oui", "ouais", "envoyer", "envoie", "vas-y", "allez-y",
        "d'accord", "bien sur",
    },
    # German
    "de": {
        "bestätigen", "bestätigt", "ja", "senden", "schicken", "mach das", "mach es",
        "weiter", "in ordnung",
    },
    # Italian
    "it": {
        "conferma", "confermato", "sì", "si", "invia", "procedi", "fallo", "va bene",
    },
    # Portuguese
    "pt": {
        "confirmar", "confirmado", "sim", "enviar", "mande", "pode enviar", "prossiga",
        "faz", "com certeza",
    },
    # Russian
    "ru": {
        "подтверждаю", "подтвердить", "да", "отправь", "отправить", "давай", "вперед",
    },
    # Hindi / Hinglish
    "hi": {
        "haan", "ha", "han", "bhejo", "bhej do", "sahi hai", "karo", "kar do", "theek hai",
    },
    # Tamil
    "ta": {
        "aam", "sari", "anupu", "anupunga", "pannu",
    },
    # Chinese
    "zh": {
        "确认", "是的", "发送", "好", "行", "执行",
    },
    # Japanese
    "ja": {
        "確認", "はい", "送信", "送って", "やって", "お願い",
    },
}

CONFIRM_WORDS: set[str] = set().union(*CONFIRM_WORDS_BY_LANG.values())

def get_allowed_confirm_words(allowed_langs: Optional[list[str]] = None) -> set[str]:
    """Return confirmation keywords filtered to configured languages (defaults to all supported languages)."""
    if allowed_langs is None:
        return CONFIRM_WORDS
    words = set(CONFIRM_WORDS_BY_LANG.get("en", set()))
    for l in (allowed_langs or ["en"]):
        code = str(l).strip().lower().split("-")[0].split("_")[0]
        if code in CONFIRM_WORDS_BY_LANG:
            words.update(CONFIRM_WORDS_BY_LANG[code])
    return words

EXPLICIT_CONFIRM_TOKENS = {
    "confirm", "confirmed", "please confirm", "confirm it", "confirm please",
    "bestätigen", "bestätigt", "confirmar", "confirmado", "confirmer", "confirmé",
    "conferma", "confermato", "確認", "确认", "подтверждаю", "подтвердить",
}

CANCEL_WORDS_BY_LANG: dict[str, set[str]] = {
    # English
    "en": {
        "cancel", "cancelled", "no", "nope", "stop", "don't", "dont", "abort",
        "never mind", "negative", "reject", "decline", "discard", "halt", "drop", "drop it",
    },
    # Spanish
    "es": {
        "no", "cancelar", "cancela", "parar", "alto", "abortar",
    },
    # French
    "fr": {
        "non", "annuler", "annule", "stop", "arrêter",
    },
    # German
    "de": {
        "nein", "abbrechen", "stopp", "halt", "nicht",
    },
    # Italian
    "it": {
        "no", "annulla", "stop", "fermati",
    },
    # Portuguese
    "pt": {
        "não", "nao", "cancelar", "pare", "parar", "abortar",
    },
    # Russian
    "ru": {
        "нет", "отмена", "отменить", "стой", "стоп",
    },
    # Hindi / Hinglish
    "hi": {
        "nahi", "mat bhejo", "ruko", "roko", "band karo",
    },
    # Tamil
    "ta": {
        "vendam", "venaam", "nillu",
    },
    # Chinese
    "zh": {
        "取消", "不", "不要", "停止",
    },
    # Japanese
    "ja": {
        "キャンセル", "いいえ", "やめて", "止めて",
    },
}

CANCEL_WORDS: set[str] = set().union(*CANCEL_WORDS_BY_LANG.values())

def get_allowed_cancel_words(allowed_langs: Optional[list[str]] = None) -> set[str]:
    """Return cancellation keywords filtered to configured languages (defaults to all supported languages)."""
    if allowed_langs is None:
        return CANCEL_WORDS
    words = set(CANCEL_WORDS_BY_LANG.get("en", set()))
    for l in (allowed_langs or ["en"]):
        code = str(l).strip().lower().split("-")[0].split("_")[0]
        if code in CANCEL_WORDS_BY_LANG:
            words.update(CANCEL_WORDS_BY_LANG[code])
    return words


def _normalize_text(text: str) -> str:
    """Normalize utterance for language-agnostic matching."""
    clean = str(text or "").lower().strip()
    # Remove leading/trailing punctuation except non-ascii letters/characters
    return re.sub(r"[^\w\s]", " ", clean, flags=re.UNICODE).strip()


def is_status_query(utterance: str) -> bool:
    """Check if utterance is an inquiry about status rather than an action or confirmation."""
    norm = _normalize_text(utterance)
    if not norm:
        return False
    status_phrases = (
        "is it sent", "is it sent yet", "did it send", "did you send it", "has it sent",
        "has it been sent", "did you send", "was it sent", "is it done", "is it done yet",
        "did it work", "did you do it", "status", "what is the status", "check status",
        "has the message been sent", "did the message go through", "is the message sent",
    )
    for p in status_phrases:
        if norm == p or norm.startswith(p + " ") or norm.endswith(" " + p):
            return True
    return False


def _is_command_or_action_utterance(norm: str) -> bool:
    """True if utterance is a full action command or complex sentence, not a confirmation token."""
    if is_status_query(norm):
        return True
    # Check prefixes that initiate actions
    for p in (
        "send a ", "send an ", "send the ", "send to ", "send this ", "send that ",
        "send message", "send msg", "send text", "send email", "send mail",
        "send whatsapp", "send him", "send her", "send them", "send their",
        "can you send", "could you send", "please send a", "please send me",
        "tell ", "ask ", "open ", "call ", "search for ", "play ",
        # Action retry/re-send phrases that must never be treated as confirm
        "send it again", "send again", "try again", "do it again", "say it again",
        "play it again", "repeat that", "repeat again",
    ):
        if norm == p.strip() or norm.startswith(p):
            return True
    # Check phrases indicating target/recipient or conversational structure
    for p in ("message to ", "text to ", "email to ", "mail to ", "call to ", "write to "):
        if p in norm:
            return True
    # Conversational negatives / queries that shouldn't match confirmation or cancellation
    for p in ("is it fine", "are you sure", "is not sent", "not sent", "doesnt make", "doesn't make", "did not", "didn't"):
        if p in norm:
            return True
    return False



def is_explicit_confirm(utterance: str) -> bool:
    """True if utterance is an explicit confirmation keyword rather than a conversational filler."""
    norm = _normalize_text(utterance)
    if not norm or _is_command_or_action_utterance(norm):
        return False
    if norm in EXPLICIT_CONFIRM_TOKENS:
        return True
    for t in EXPLICIT_CONFIRM_TOKENS:
        if norm == t or norm.startswith(t + " ") or norm.endswith(" " + t):
            return True
    return False


def matches_confirm(utterance: str, allowed_langs: Optional[list[str]] = None) -> bool:
    """True if utterance expresses confirmation in any configured language."""
    norm = _normalize_text(utterance)
    if not norm:
        return False
    if _is_command_or_action_utterance(norm):
        return False

    active_confirm_words = get_allowed_confirm_words(allowed_langs)
    if norm in active_confirm_words:
        return True
    # Multi-word phrase matching
    confirm_phrases = (
        "go ahead", "do it", "send it", "please do", "please send", "yes please",
        "yes go ahead", "yeah go ahead", "ok do it", "okay do it", "confirm it",
        "confirm please", "proceed please", "de acuerdo", "in ordnung", "va bene",
        "com certeza", "bhej do", "kar do", "theek hai"
    )
    for phrase in confirm_phrases:
        if norm == phrase or norm.startswith(phrase + " ") or norm.endswith(" " + phrase):
            tokens = phrase.split()
            if any(t in active_confirm_words for t in tokens):
                return True

    words = norm.split()
    # A voice confirmation token is short (at most 4 words)
    if len(words) <= 4:
        first = words[0]
        if first in active_confirm_words or first in ("yes", "yeah", "yep", "yup", "sure", "ok", "okay"):
            safe_fillers = {"please", "jarvis", "that", "it", "ahead", "do", "now", "go", "proceed", "send", "confirm"}
            if all(w in active_confirm_words or w in safe_fillers for w in words):
                return True
    return False


def matches_cancel(utterance: str, allowed_langs: Optional[list[str]] = None) -> bool:
    """True if utterance expresses cancellation in any configured language."""
    norm = _normalize_text(utterance)
    if not norm:
        return False
    if _is_command_or_action_utterance(norm):
        return False
    active_cancel_words = get_allowed_cancel_words(allowed_langs)
    if norm in active_cancel_words:
        return True
    cancel_phrases = (
        "never mind", "don't do it", "dont do it", "mat bhejo", "band karo",
        "no cancel", "no stop", "cancel it", "cancel that", "stop it",
        "don't send", "dont send", "no don't", "no dont", "no thanks",
        "no thank you", "please don't", "please dont"
    )
    for phrase in cancel_phrases:
        if norm == phrase or norm.startswith(phrase + " ") or norm.endswith(" " + phrase):
            return True

    words = norm.split()
    # A voice cancellation token is short (at most 4 words)
    if len(words) <= 4:
        first = words[0]
        if first in ("no", "nope", "nah", "nahi", "non", "nein"):
            safe_fillers = {"please", "jarvis", "thanks", "thank", "you", "it", "that", "dont", "don't", "stop", "cancel", "never", "mind"}
            if all(w in CANCEL_WORDS or w in safe_fillers for w in words):
                return True
    return False


# ── Canonicalization & Equivalence Helpers ────────────────────────────────────

def canonicalize_params(tool: str, params: Optional[dict]) -> dict:
    """
    Canonicalize tool parameters for deterministic deduplication and comparison.
    Ignores default/redundant fields (action="send_message", platform="whatsapp", internal tokens),
    normalizes key order, case, and whitespace.
    """
    if not params:
        return {}
    clean_params: Dict[str, Any] = {}
    for k, v in params.items():
        k_clean = str(k).lower().strip()
        # Filter internal / meta parameters
        if k_clean in ("_execution_authorized", "confirmed", "timestamp", "ts"):
            continue
        # Redundant action name (e.g. action="send_message" / action="whatsapp_send")
        if k_clean == "action" and str(v).lower().strip() in (
            "send_message", "whatsapp_send", "whatsapp", "send", "message", "execute", ""
        ):
            continue
        # Redundant platform="whatsapp"
        if k_clean == "platform" and str(v).lower().strip() in ("whatsapp", "wp", "wapp"):
            continue
        # Clean value string
        if isinstance(v, str):
            clean_params[k_clean] = v.strip()
        else:
            clean_params[k_clean] = v

    # Canonicalize recipient / contact (pop all alias keys)
    recip = ""
    for r_key in ("contact", "receiver", "recipient", "to"):
        if r_key in clean_params:
            val = str(clean_params.pop(r_key) or "").strip()
            if not recip and val:
                recip = val
    if recip:
        clean_params["contact"] = re.sub(r"\s+", " ", recip).strip().lower()

    # Canonicalize message text (pop all alias keys)
    msg = ""
    for m_key in ("text", "message", "message_text"):
        if m_key in clean_params:
            val = str(clean_params.pop(m_key) or "").strip()
            if not msg and val:
                msg = val
    if msg:
        clean_params["text"] = re.sub(r"\s+", " ", msg).strip()

    # Canonicalize boolean formal (not distinguishing recipient/message)
    clean_params.pop("formal", None)

    # Canonicalize file path / filename (slashes, whitespace, lowercased on windows)
    for p_key in ("path", "filepath", "filename", "destination", "folder"):
        if p_key in clean_params:
            p_val = str(clean_params[p_key] or "").strip().strip("'\"")
            p_norm = p_val.replace("\\", "/").rstrip("/")
            import platform
            if platform.system() == "Windows":
                p_norm = p_norm.lower()
            clean_params[p_key] = p_norm

    # Canonicalize target / app name
    for a_key in ("target", "app_name", "app", "name"):
        if a_key in clean_params and isinstance(clean_params[a_key], str):
            clean_params[a_key] = re.sub(r"\s+", " ", clean_params[a_key]).strip().lower()

    # Return sorted dictionary by key for consistent hashing/equality
    return dict(sorted(clean_params.items()))


def actions_equivalent(
    tool1: str,
    params1: Optional[dict],
    tool2: str,
    params2: Optional[dict],
) -> bool:
    """True if two actions represent the same logical operation with equivalent parameters."""
    t1 = str(tool1 or "").lower().strip()
    t2 = str(tool2 or "").lower().strip()
    wa_tools = {"whatsapp_send", "whatsapp", "send_message"}
    if t1 in wa_tools and t2 in wa_tools:
        # Both are WhatsApp messaging actions
        p1 = canonicalize_params(t1, params1)
        p2 = canonicalize_params(t2, params2)
        return p1 == p2
    if t1 != t2:
        return False
    return canonicalize_params(t1, params1) == canonicalize_params(t2, params2)


# ── PendingAction Dataclass ──────────────────────────────────────────────────

class PendingAction:
    """Deterministic in-memory pending action store object."""

    def __init__(
        self,
        id: Optional[str] = None,
        tool: str = "",
        params: Optional[dict] = None,
        created_at: Optional[float] = None,
        expires_in: float = TIMEOUT_SECONDS,
        status: str = "needs_confirmation",
        executed: bool = False,
        run: Optional[Callable[[], Any]] = None,
        title: str = "",
        detail: str = "",
        risk_level: str = "confirmation",
        payment_details: Optional[dict] = None,
        visual_prompt: bool = False,
        result: Optional[Any] = None,
        tier: Optional[RiskTier] = None,
        turn_id: Optional[str] = None,
        # Legacy backward-compatibility parameters
        key: Optional[str] = None,
        action: Optional[str] = None,
        parameters: Optional[dict] = None,
        at: Optional[float] = None,
    ):
        self.id = id or f"pending_{int(time.time() * 1000)}_{uuid.uuid4().hex[:6]}"
        self.tool = tool or action or key or ""
        self.params = dict(params if params is not None else (parameters if parameters is not None else {}))
        self.created_at = created_at if created_at is not None else (at if at is not None else time.monotonic())
        self.expires_in = float(expires_in)
        self.status = status
        self.executed = executed
        self.executed_at: Optional[float] = None
        self.run = run
        self.title = title or f"Execute {self.tool}"
        self.detail = detail or ""
        self.risk_level = risk_level
        self.tier: RiskTier = parse_tier(tier) or parse_tier(risk_level) or RiskTier.MEDIUM
        self.payment_details = payment_details
        self.visual_prompt = visual_prompt
        self.result = result
        self.prompt_count = 0
        self.turn_id = turn_id
        self.prompt_spoken_at: Optional[float] = None
        self.voice_confirmed: bool = False
        self.voice_confirmed_at: Optional[float] = None
        self.on_cancel: Optional[Callable[[], Any]] = None
        self.button_confirmed: bool = False
        self.button_confirmed_at: Optional[float] = None

        # Ensure contact and text params are populated if receiver/message were used
        if "contact" not in self.params and "receiver" in self.params:
            self.params["contact"] = self.params["receiver"]
        if "text" not in self.params:
            for k in ("message_text", "message"):
                if k in self.params:
                    self.params["text"] = self.params[k]
                    break

    def is_dual_confirmation_required(self) -> bool:
        """HIGH tier actions require BOTH voice confirmation AND on-screen button press."""
        return self.tier == RiskTier.HIGH

    def is_fully_confirmed(self) -> bool:
        """Check if all required confirmation factors have been satisfied."""
        if self.is_dual_confirmation_required():
            return self.voice_confirmed and self.button_confirmed
        return self.voice_confirmed or self.button_confirmed


    # Backward-compatible properties
    @property
    def key(self) -> str:
        return self.tool

    @key.setter
    def key(self, val: str) -> None:
        self.tool = val

    @property
    def action(self) -> str:
        return self.tool

    @action.setter
    def action(self, val: str) -> None:
        self.tool = val

    @property
    def parameters(self) -> dict:
        return self.params

    @parameters.setter
    def parameters(self, val: dict) -> None:
        self.params = val

    @property
    def at(self) -> float:
        return self.created_at

    @at.setter
    def at(self, val: float) -> None:
        self.created_at = val

    def is_expired(self, now: Optional[float] = None) -> bool:
        t = now if now is not None else time.monotonic()
        return (t - self.created_at) > self.expires_in

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "tool": self.tool,
            "params": self.params,
            "created_at": self.created_at,
            "expires_in": self.expires_in,
            "status": self.status,
            "executed": self.executed,
            "title": self.title,
            "detail": self.detail,
        }


_VISUAL_CONFIRM_LEVELS = ("high_impact", "high", "heavy", "sensitive", "destructive")


def requires_visual_prompt(risk_level: str, payment_details: Optional[dict] = None, tier: Optional[RiskTier] = None) -> bool:
    """Confirmation UI policy: HIGH tier actions strictly require visual prompt."""
    if tier == RiskTier.HIGH:
        return True
    if payment_details:
        return True
    lvl = str(risk_level or "").strip().lower()
    return any(tok in lvl for tok in _VISUAL_CONFIRM_LEVELS)


# Callbacks wired to UI banner
_show_cb: Optional[Callable[..., None]] = None
_hide_cb: Optional[Callable[[], None]] = None
_log_cb: Optional[Callable[[str], None]] = None
_feedback_cb: Optional[Callable[[outcome.ActionResult, PendingAction], None]] = None


def is_hud_available() -> bool:
    """Check if on-screen HUD window is active and available for physical button confirmation."""
    return _show_cb is not None


def bind(show, hide, log=None) -> None:
    """Wire this module to the HUD banner. Called once from main.py / live_session at startup."""
    global _show_cb, _hide_cb, _log_cb
    _show_cb, _hide_cb, _log_cb = show, hide, log


def set_feedback_callback(cb: Optional[Callable[[outcome.ActionResult, PendingAction], None]]) -> None:
    """Wire a callback to feed confirmed execution results back to the active session immediately."""
    global _feedback_cb
    _feedback_cb = cb


def _log(msg: str) -> None:
    if _log_cb:
        try:
            _log_cb(msg)
        except Exception:
            pass


class ConfirmationManager:
    """Centralized manager and store for pending confirmation requests and resolutions."""

    _lock = threading.RLock()
    _store: Dict[str, PendingAction] = {}
    _active_id: Optional[str] = None
    _last_expired: Optional[PendingAction] = None
    _last_executed: Optional[PendingAction] = None
    _executed_ids: set[str] = set()

    @classmethod
    def reset_state(cls) -> None:
        """Reset internal store and state (primarily for tests)."""
        with cls._lock:
            cls._store.clear()
            cls._active_id = None
            cls._last_expired = None
            cls._last_executed = None
            cls._executed_ids.clear()
        if _hide_cb:
            try:
                _hide_cb()
            except Exception:
                pass

    @classmethod
    def has_active_pending(cls) -> bool:
        """True if an active, unexpired pending confirmation exists."""
        with cls._lock:
            return cls.get_pending_internal() is not None

    @classmethod
    def save_pending(
        cls,
        tool: str,
        params: dict,
        run: Optional[Callable[[], Any]] = None,
        expires_in: float = TIMEOUT_SECONDS,
        title: str = "",
        detail: str = "",
        risk_level: str = "confirmation",
        payment_details: Optional[dict] = None,
        visual_prompt: bool = False,
        action_id: Optional[str] = None,
        tier: Optional[RiskTier] = None,
        turn_id: Optional[str] = None,
    ) -> PendingAction:
        """Save a pending action into the store deterministically without launching any app."""
        parsed_tier = parse_tier(tier) or parse_tier(risk_level) or RiskTier.MEDIUM
        with cls._lock:
            # 1. Canonical parameter comparison against active pending action
            active_p = cls.get_pending_internal()
            if active_p is not None and actions_equivalent(active_p.tool, active_p.params, tool, params):
                if run is not None:
                    active_p.run = run
                if title:
                    active_p.title = title
                if detail:
                    active_p.detail = detail
                if parsed_tier:
                    active_p.tier = parsed_tier
                return active_p

            # Check store for non-active pending actions that are equivalent and unexpired
            for stored_p in cls._store.values():
                if not stored_p.executed and not stored_p.is_expired() and stored_p.status == "needs_confirmation":
                    if actions_equivalent(stored_p.tool, stored_p.params, tool, params):
                        if run is not None:
                            stored_p.run = run
                        if parsed_tier:
                            stored_p.tier = parsed_tier
                        cls._active_id = stored_p.id
                        return stored_p

            old_p = active_p
            p = PendingAction(
                id=action_id,
                tool=tool,
                params=params,
                created_at=time.monotonic(),
                expires_in=expires_in,
                run=run,
                title=title or f"Execute {tool}",
                detail=detail or "",
                risk_level=risk_level,
                payment_details=payment_details,
                visual_prompt=visual_prompt,
                tier=parsed_tier,
                turn_id=turn_id,
            )
            cls._store[p.id] = p
            cls._active_id = p.id

        if old_p is not None and old_p.id != p.id:
            _log(f"SYS: Replaced pending action '{old_p.title}' with '{p.title}'")

        return p

    @classmethod
    def request_action(
        cls,
        action: str,
        parameters: dict,
        risk_level: str,
        title: str,
        detail: str,
        run: Callable[[], str],
        payment_details: Optional[dict] = None,
        action_id: Optional[str] = None,
        tier: Optional[RiskTier] = None,
        turn_id: Optional[str] = None,
        player=None,
    ) -> str:
        """Park an action behind the confirmation gate."""
        parsed_tier = parse_tier(tier) or parse_tier(risk_level) or RiskTier.MEDIUM

        # Learning mode safeguard: Keep Jarvis purely observant during learning (no execution, no confirmations)
        try:
            from core.skill_learning.learning_manager import LearningManager
            lm = LearningManager.get_instance()
            if lm and lm.is_learning_active():
                _log(f"SYS: Suppressed confirmation for '{action}' because learning mode is active.")
                return f"Learning mode is active. Jarvis is purely observant and will not execute '{action}' or request confirmations."
        except Exception:
            pass

        # Safeguard: status checks and read-only actions must never be parked for confirmation
        try:
            from core.permissions import ActionPermissionManager, ActionRiskLevel
            if ActionPermissionManager.get_risk_level(action, parameters) == ActionRiskLevel.IMMEDIATE:
                res = run()
                return str(res)
        except Exception:
            pass

        # HIGH tier fail-closed safeguard: If HUD is unavailable, reject action immediately
        if parsed_tier == RiskTier.HIGH and not is_hud_available():
            refuse_msg = "High-risk actions require on-screen confirmation; please open the Jarvis window."
            _log(f"SYS: Refused high-risk action '{title}' because HUD is unavailable.")
            return f"[CONFIRMATION_REFUSED] {refuse_msg}"

        show_visual = (parsed_tier == RiskTier.HIGH) or requires_visual_prompt(risk_level, payment_details=payment_details, tier=parsed_tier)

        p = cls.save_pending(
            tool=action,
            params=parameters,
            run=run,
            expires_in=TIMEOUT_SECONDS,
            title=title,
            detail=detail,
            risk_level=risk_level,
            payment_details=payment_details,
            visual_prompt=show_visual,
            action_id=action_id,
            tier=parsed_tier,
            turn_id=turn_id,
        )

        p.prompt_count += 1
        if p.prompt_count > 1:
            _log(f"SYS: Already prompted for pending action '{p.title}' (count={p.prompt_count})")
            return f"[CONFIRMATION_PENDING] Still awaiting confirmation for {title}. Say confirm to proceed or no to cancel."

        if show_visual:
            cb_to_call = _show_cb if _show_cb is not None else (getattr(player, "show_confirm", None) if player else None)
            if cb_to_call is not None:
                try:
                    # Pass tier if signature supports it, else title and detail
                    import inspect
                    sig = inspect.signature(cb_to_call)
                    if len(sig.parameters) >= 3:
                        cb_to_call(title, detail, str(parsed_tier.value))
                    else:
                        cb_to_call(title, detail)
                except Exception:
                    try:
                        cb_to_call(title, detail)
                    except Exception:
                        pass
            _log(f"SYS: Awaiting confirmation — {title} [{parsed_tier.value}] (id={p.id})")
        else:
            if _hide_cb is not None:
                try:
                    _hide_cb()
                except Exception:
                    pass
            _log(f"SYS: Awaiting voice confirmation — {title} [{parsed_tier.value}] (id={p.id})")

        # Check muted states
        is_mic_muted = False
        if player is not None and getattr(player, "mic_muted", False):
            is_mic_muted = True

        # Voice prompt phrasing
        if payment_details:
            amt = payment_details.get("amount") or "the specified amount"
            recip = payment_details.get("recipient") or payment_details.get("merchant") or "the merchant"
            return (
                f"[CONFIRMATION_PENDING] Shall I proceed with payment of {amt} to {recip}? "
                f"Say confirm to execute, or no to cancel."
            )
        elif is_mic_muted:
            return (
                f"[CONFIRMATION_PENDING] Shall I proceed with {title}? "
                f"Note: microphone is muted, please click Confirm or unmute."
            )
        elif parsed_tier == RiskTier.HIGH:
            return (
                f"[CONFIRMATION_PENDING] Shall I proceed with {title}? "
                f"Note: {detail}. Say confirm AND click CONFIRM on screen to execute, or say no to cancel."
            )
        elif detail and any(k in action.lower() or k in title.lower() for k in ("message", "whatsapp", "email", "mail", "chat", "send", "prompt", "reply")):
            msg_body = detail
            if msg_body.lower().startswith("send message "):
                msg_body = msg_body[13:].strip()
            if msg_body.lower().startswith("message: "):
                msg_body = msg_body[9:].strip()
            return f"[CONFIRMATION_PENDING] Shall I {title.lower() if title.lower().startswith('send') else f'send to {title}'}: {msg_body}? Say confirm to send, or no to cancel."
        elif detail:
            return f"[CONFIRMATION_PENDING] Shall I proceed with {title}: {detail}? Say confirm to execute, or no to cancel."
        else:
            return f"[CONFIRMATION_PENDING] Shall I proceed with {title}? Say confirm to execute, or no to cancel."


    @classmethod
    def discard_pending(cls, reason: str = "") -> None:
        """Discard any currently active pending action."""
        with cls._lock:
            p = cls.get_pending_internal()
            if p is not None:
                p.status = "cancelled"
            cls._active_id = None
        if _hide_cb:
            try:
                _hide_cb()
            except Exception:
                pass
        if p is not None:
            _log(f"SYS: Discarded pending action — {p.title} ({reason or 'manual'})")

    @classmethod
    def get_pending_internal(cls) -> Optional[PendingAction]:
        """Internal lock-free check for active pending action."""
        if not cls._active_id:
            return None
        p = cls._store.get(cls._active_id)
        if p is None:
            return None
        if p.is_expired():
            p.status = "expired"
            cls._last_expired = p
            cls._active_id = None
            cb = getattr(p, "on_cancel", None)
            if callable(cb):
                try:
                    cb()
                except Exception:
                    pass
            return None
        if p.executed or p.status in ("executed", "cancelled", "superseded"):
            return None
        return p

    @classmethod
    def supersede_pending(cls, action_id: str) -> bool:
        """Mark an active PendingAction as superseded so it can never be confirmed."""
        with cls._lock:
            p = cls._store.get(action_id)
            if p is None or p.executed or p.status in ("executed", "cancelled", "superseded"):
                return False
            p.status = "superseded"
            if cls._active_id == action_id:
                cls._active_id = None
            return True

    @classmethod
    def get_pending(cls, action_id: Optional[str] = None) -> Optional[PendingAction]:
        """Return the current active pending action, or None if empty or expired."""
        with cls._lock:
            if action_id:
                p = cls._store.get(action_id)
                if p is not None and p.is_expired():
                    p.status = "expired"
                    cls._last_expired = p
                    return None
                return p
            return cls.get_pending_internal()

    @classmethod
    def pending_title(cls) -> str:
        """Return title of current pending action, or '' if none/expired."""
        with cls._lock:
            p = cls.get_pending_internal()
            return p.title if p else ""

    @classmethod
    def get_recent_execution(
        cls,
        tool_name: str,
        params: Optional[dict] = None,
        seconds: float = 60.0,
    ) -> Optional[PendingAction]:
        """Return a recently executed, verified (STATUS_DONE) action matching tool and params."""
        now = time.monotonic()
        with cls._lock:
            for p in reversed(list(cls._store.values())):
                if (p.executed or p.id in cls._executed_ids) and p.executed_at is not None:
                    if (now - p.executed_at) <= seconds:
                        if p.result is not None:
                            norm = outcome.normalize_result(p.result, action_name=p.tool)
                            if norm.status != outcome.STATUS_DONE:
                                continue
                        else:
                            continue
                        if params is not None:
                            if actions_equivalent(p.tool, p.params, tool_name, params):
                                return p
                        else:
                            if p.tool.lower().strip() == tool_name.lower().strip():
                                return p
        return None

    @classmethod
    def has_recent_execution(cls, tool_name: str, params: Optional[dict] = None, seconds: float = 5.0) -> bool:
        """Check if a tool was executed via confirmation within the last N seconds."""
        return cls.get_recent_execution(tool_name, params=params, seconds=seconds) is not None

    @classmethod
    def _execute_saved_action(cls, p: PendingAction, player=None) -> Any:
        """Execute saved params exactly once."""
        if p.run is not None:
            return p.run()

        # Direct execution fallback for standard tools if run callable was not bound
        if p.tool in ("whatsapp_send", "whatsapp"):
            from plugins import whatsapp_automation
            auth_params = {**p.params, "_execution_authorized": True, "confirmed": True}
            return whatsapp_automation.run(auth_params, player=player)
        elif p.tool == "send_message":
            import importlib
            sm = importlib.import_module("actions.send_message")
            auth_params = {**p.params, "_execution_authorized": True, "confirmed": True}
            return sm.send_message(auth_params, player=player)
        else:
            from core.action_loader import get_registry
            reg = get_registry()
            if reg and reg.has(p.tool):
                auth_params = {**p.params, "_execution_authorized": True, "confirmed": True}
                return reg.run(p.tool, auth_params, ctx={"player": player})
            return "Done."

    @classmethod
    def resolve_by_button(
        cls, accepted: bool, action_id: Optional[str] = None, sync: bool = False, player=None
    ) -> Tuple[bool, str]:
        """Process an on-screen button click from the HUD banner.
        Returns: (executed: bool, message: str)
        """
        with cls._lock:
            if action_id:
                p = cls._store.get(action_id)
            else:
                p = cls.get_pending_internal()

            if p is None:
                return False, "There is nothing pending to confirm."

            if not accepted:
                p.status = "cancelled"
                cls._active_id = None
                if _hide_cb:
                    try:
                        _hide_cb()
                    except Exception:
                        pass
                _log(f"SYS: User clicked CANCEL — cancelled {p.title}")
                return False, f"Cancelled {p.title}."

            if p.is_expired():
                p.status = "expired"
                cls._last_expired = p
                cls._active_id = None
                if _hide_cb:
                    try:
                        _hide_cb()
                    except Exception:
                        pass
                _log(f"SYS: Confirmation expired — {p.title}")
                return False, "That confirmation timed out, please ask again."

            if p.executed or p.id in cls._executed_ids:
                dup_msg = "Already sent." if p.tool in ("whatsapp_send", "whatsapp", "send_message") else f"Already done. Action '{p.title}' has already been executed."
                return False, dup_msg

            p.button_confirmed = True
            p.button_confirmed_at = time.monotonic()

            if p.is_dual_confirmation_required() and not p.voice_confirmed:
                _log(f"SYS: Button confirmed for '{p.title}'. Awaiting spoken confirmation...")
                return False, "Button confirmed. Please say confirm to execute."

            # Mark executed immediately before invoking run to reject concurrent duplicates
            p.status = "executed"
            p.executed = True
            p.executed_at = time.monotonic()
            cls._executed_ids.add(p.id)
            cls._last_executed = p
            cls._active_id = None

        if _hide_cb:
            try:
                _hide_cb()
            except Exception:
                pass

        if sync:
            try:
                res = cls._execute_saved_action(p, player=player)
                p.result = res
                _log(f"SYS: Confirmed — {p.title}. {res}")
                if _feedback_cb:
                    try:
                        res_obj = outcome.normalize_result(res, action_name=p.tool)
                        _feedback_cb(res_obj, p)
                    except Exception:
                        pass
                return True, str(res)
            except Exception as e:
                _log(f"ERR: {p.title} failed — {e}")
                return False, str(e)

        # Execute on background worker thread
        def _worker():
            try:
                res = cls._execute_saved_action(p, player=player)
                p.result = res
                _log(f"SYS: Confirmed — {p.title}. {res}")
                if _feedback_cb:
                    try:
                        res_obj = outcome.normalize_result(res, action_name=p.tool)
                        _feedback_cb(res_obj, p)
                    except Exception:
                        pass
            except Exception as e:
                _log(f"ERR: {p.title} failed — {e}")

        threading.Thread(
            target=_worker,
            daemon=True,
            name=f"confirm-btn-{p.id}",
        ).start()
        return True, f"Executing confirmed action {p.title}."

    @classmethod
    def resolve(cls, accepted: bool, action_id: Optional[str] = None, sync: bool = False, player=None) -> bool:
        """Backward-compatible resolve call routing through button resolution."""
        ok, _ = cls.resolve_by_button(accepted, action_id=action_id, sync=sync, player=player)
        return ok

    @classmethod
    def intercept_confirmation(
        cls,
        utterance: str,
        player=None,
        speak=None,
        turn_id: Optional[str] = None,
    ) -> Optional[outcome.ActionResult]:
        """
        Intercept confirmation or cancellation utterances BEFORE the model sees them.
        Deterministic and language-agnostic.

        Returns:
            - outcome.ActionResult when resolved or handled.
            - None if utterance does not match confirmation or cancellation vocabulary.
        """
        # Reject voice input during TTS playback (echo)
        if player is not None:
            if getattr(player, "is_speaking", False) or getattr(player, "_tts_playing", False):
                _log(f"SYS: Ignored utterance during TTS playback (echo): '{utterance}'")
                return None

        # Status queries ("is it sent yet?") never match confirmations or cancellations
        if is_status_query(utterance):
            return None

        # Check if we are in WhatsApp draft review mode or Spotify disambiguation mode
        with cls._lock:
            active_p = cls.get_pending_internal()
            in_draft_review = active_p is not None and active_p.tool in ("whatsapp_send", "whatsapp")
            in_spotify_disambig = (
                active_p is not None
                and active_p.tool == "spotify_control"
                and isinstance(active_p.params.get("candidates"), list)
                and len(active_p.params.get("candidates") or []) > 1
            )

        is_conf = False
        is_canc = False
        clean_utt = utterance
        try:
            from core.activation_gate import strip_jarvis_prefix

            stripped = strip_jarvis_prefix(utterance)
            if stripped:
                clean_utt = stripped
        except Exception:
            pass

        if in_spotify_disambig:
            low_u = re.sub(r"[^\w\s]", "", str(clean_utt or "").strip().lower())
            if re.search(r"\b(second|2nd|two|alternative|other one|the second one)\b", low_u):
                is_canc = True

        if in_draft_review:
            is_conf = is_strict_draft_confirm(clean_utt)
            is_canc = is_strict_draft_cancel(clean_utt)
        elif not (in_spotify_disambig and is_canc):
            is_conf = matches_confirm(clean_utt)
            is_canc = matches_cancel(clean_utt)

        if not (is_conf or is_canc):
            if in_draft_review:
                # Keep the whatsapp_send draft alive so the model can revise it
                return None
            # If user asks for something else or changes subject, clear stale pending action (Part 4.2)
            with cls._lock:
                p = cls.get_pending_internal()
                if p is not None and (
                    _is_command_or_action_utterance(utterance.strip().lower())
                    or len(utterance.strip().split()) >= 3
                ):
                    p.status = "cancelled"
                    cls._active_id = None
                    cls._store.pop(p.id, None)
                    if _hide_cb:
                        try:
                            _hide_cb()
                        except Exception:
                            pass
                    _log(f"Cleared pending action '{p.title}' because user changed subject / asked for something else.")
            return None

        # Handle cancellation
        if is_canc:
            on_cancel_cb = None
            with cls._lock:
                p = cls.get_pending_internal()
                if p is not None:
                    p.status = "cancelled"
                    cls._active_id = None
                    on_cancel_cb = getattr(p, "on_cancel", None)
                    msg = f"Cancelled {p.title}."
                else:
                    msg = "No pending action to cancel."

            if callable(on_cancel_cb):
                try:
                    on_cancel_cb()
                except Exception:
                    pass

            if _hide_cb:
                try:
                    _hide_cb()
                except Exception:
                    pass

            if player and hasattr(player, "write_log"):
                try:
                    player.write_log(f"SYS: {msg}")
                except Exception:
                    pass
            if speak:
                try:
                    speak(msg)
                except Exception:
                    pass

            return outcome.ActionResult(
                status="failed" if "No pending" in msg else "cancelled",
                action=p.tool if p else "confirmation",
                success=False,
                verified=False,
                message=msg,
                data={"id": p.id if p else None, "cancelled": True},
            )

        # Handle confirmation
        with cls._lock:
            p = cls.get_pending_internal()
            last_exp = cls._last_expired

            # 1. No active pending action
            if p is None:
                # Check if an action was recently executed (reject duplicates for any confirmation token e.g. confirm, yes, proceed)
                last_exec = cls._last_executed
                if last_exec is None:
                    for item in reversed(list(cls._store.values())):
                        if item.executed or item.id in cls._executed_ids:
                            last_exec = item
                            break

                if last_exec is not None and (last_exec.executed or last_exec.id in cls._executed_ids):
                    dup_msg = "Already sent." if last_exec.tool in ("whatsapp_send", "whatsapp", "send_message") else f"Already done. Action '{last_exec.title}' has already been executed."
                    if player and hasattr(player, "write_log"):
                        try:
                            player.write_log(f"SYS: {dup_msg}")
                        except Exception:
                            pass
                    return outcome.result_done(
                        last_exec.tool,
                        message=dup_msg,
                        data={"id": last_exec.id, "duplicate": True},
                    )

                # If no recently executed action and no pending action:
                # Conversational tokens ("okay", "yes please", "sure") return None
                if not is_explicit_confirm(utterance):
                    return None

                if last_exp is None:
                    for item in reversed(list(cls._store.values())):
                        if item.is_expired():
                            last_exp = item
                            break

                if last_exp is not None:
                    cls._last_expired = None
                    cls._store.pop(last_exp.id, None)
                    ask_msg = "That confirmation expired and timed out, please ask again."
                    if player and hasattr(player, "write_log"):
                        try:
                            player.write_log(f"SYS: {ask_msg}")
                        except Exception:
                            pass
                    if speak:
                        try:
                            speak(ask_msg)
                        except Exception:
                            pass
                    return outcome.result_failed(
                        "confirmation",
                        ask_msg,
                        data={"id": last_exp.id, "expired": True, "no_pending": True},
                    )

                # Confirm with no pending action -> says nothing to confirm
                ask_msg = "There is nothing to confirm."
                if player and hasattr(player, "write_log"):
                    try:
                        player.write_log(f"SYS: {ask_msg}")
                    except Exception:
                        pass
                if speak:
                    try:
                        speak(ask_msg)
                    except Exception:
                        pass
                return outcome.result_failed("confirmation", ask_msg, data={"no_pending": True})

            # 2. Check same-turn debounce / turn id
            # A confirm utterance in the SAME turn that requested the action must not confirm it
            if turn_id and p.turn_id and turn_id == p.turn_id:
                _log(f"SYS: Ignored confirm in same turn as request for '{p.title}'")
                return None


            # 3. Check duplicate execution: key by pending id, mark executed, reject duplicates
            if p.executed or p.id in cls._executed_ids:
                dup_msg = "Already sent." if p.tool in ("whatsapp_send", "whatsapp", "send_message") else f"Already done. Action '{p.title}' has already been executed."
                if player and hasattr(player, "write_log"):
                    try:
                        player.write_log(f"SYS: {dup_msg}")
                    except Exception:
                        pass
                return outcome.result_done(
                    p.tool,
                    message=dup_msg,
                    verified=True,
                    data={"id": p.id, "duplicate": True},
                )

            # Record voice confirmation
            p.voice_confirmed = True
            p.voice_confirmed_at = time.monotonic()

            # For HIGH risk actions, check if button was also confirmed
            if p.is_dual_confirmation_required() and not p.button_confirmed:
                wait_msg = f"Spoken confirmation received. Please click CONFIRM button on the screen to execute {p.title}."
                _log(f"SYS: {wait_msg}")
                if player and hasattr(player, "_confirm_overlay") and player._confirm_overlay:
                    try:
                        if hasattr(player._confirm_overlay, "set_voice_confirmed"):
                            player._confirm_overlay.set_voice_confirmed(True)
                    except Exception:
                        pass
                if speak and not (player and getattr(player, "muted", False)):
                    try:
                        speak(wait_msg)
                    except Exception:
                        pass
                return outcome.ActionResult(
                    status=outcome.STATUS_NEEDS_CONFIRMATION,
                    action=p.tool,
                    success=False,
                    verified=False,
                    message=wait_msg,
                    data={"id": p.id, "voice_confirmed": True, "waiting_button": True, "tier": str(p.tier.value)},
                )

            # Mark executed immediately under lock
            p.status = "executed"
            p.executed = True
            p.executed_at = time.monotonic()
            cls._executed_ids.add(p.id)
            cls._last_executed = p
            cls._active_id = None

        if _hide_cb:
            try:
                _hide_cb()
            except Exception:
                pass


        # 3. Execute saved params exactly once
        try:
            raw_res = cls._execute_saved_action(p, player=player)
            p.result = raw_res
            res_obj = outcome.normalize_result(raw_res, action_name=p.tool)
            if not res_obj.action:
                res_obj.action = p.tool
            if res_obj.status != outcome.STATUS_DONE:
                with cls._lock:
                    if cls._last_executed is p:
                        cls._last_executed = None

            speech_text = res_obj.message or res_obj.to_speech_text()
            if player and hasattr(player, "write_log"):
                try:
                    player.write_log(f"SYS: Confirmed — {p.title}. {speech_text}")
                except Exception:
                    pass
            if speak:
                try:
                    speak(speech_text)
                except Exception:
                    pass

            if _feedback_cb:
                try:
                    _feedback_cb(res_obj, p)
                except Exception as fb_err:
                    _log(f"ERR: feedback callback failed: {fb_err}")

            return res_obj
        except Exception as e:
            err_res = outcome.result_failed(p.tool, f"Execution failed: {e}", error=str(e))
            p.result = err_res
            if _feedback_cb:
                try:
                    _feedback_cb(err_res, p)
                except Exception:
                    pass
            return err_res

    @classmethod
    def resolve_by_voice(cls, utterance: str) -> Optional[bool]:
        """Backward-compatible voice resolution check returning bool or None."""
        if not cls.pending_title():
            # If nothing pending, check if cancel was said
            if matches_cancel(utterance):
                return False
            return None

        if matches_confirm(utterance):
            return cls.resolve(True)
        if matches_cancel(utterance):
            cls.resolve(False)
            return False
        return None


# ── Backward-compatible module-level functions ───────────────────────────────

def save_pending(
    tool: str,
    params: dict,
    run: Optional[Callable[[], Any]] = None,
    expires_in: float = TIMEOUT_SECONDS,
    title: str = "",
    detail: str = "",
    risk_level: str = "confirmation",
    payment_details: Optional[dict] = None,
    visual_prompt: bool = False,
    action_id: Optional[str] = None,
    tier: Optional[RiskTier] = None,
    turn_id: Optional[str] = None,
) -> PendingAction:
    return ConfirmationManager.save_pending(
        tool=tool,
        params=params,
        run=run,
        expires_in=expires_in,
        title=title,
        detail=detail,
        risk_level=risk_level,
        payment_details=payment_details,
        visual_prompt=visual_prompt,
        action_id=action_id,
        tier=tier,
        turn_id=turn_id,
    )


def request_action(
    action: str,
    parameters: dict,
    risk_level: str = "confirmation",
    title: str = "",
    detail: str = "",
    run: Optional[Callable[[], str]] = None,
    payment_details: Optional[dict] = None,
    action_id: Optional[str] = None,
    tier: Optional[RiskTier] = None,
    turn_id: Optional[str] = None,
    player=None,
) -> str:
    return ConfirmationManager.request_action(
        action=action,
        parameters=parameters,
        risk_level=risk_level,
        title=title,
        detail=detail,
        run=run or (lambda: "Done."),
        payment_details=payment_details,
        action_id=action_id,
        tier=tier,
        turn_id=turn_id,
        player=player,
    )


def request(key: str, title: str, detail: str, run: Callable[[], str]) -> str:
    """Backward-compatible request wrapper."""
    return ConfirmationManager.request_action(
        action=key,
        parameters={},
        risk_level="confirmation",
        title=title,
        detail=detail,
        run=run,
    )


def resolve(accepted: bool, action_id: Optional[str] = None, sync: bool = False, player=None) -> bool:
    return ConfirmationManager.resolve(accepted, action_id=action_id, sync=sync, player=player)


def resolve_by_button(accepted: bool, action_id: Optional[str] = None, sync: bool = False, player=None) -> Tuple[bool, str]:
    return ConfirmationManager.resolve_by_button(accepted, action_id=action_id, sync=sync, player=player)


def resolve_by_voice(utterance: str) -> Optional[bool]:
    return ConfirmationManager.resolve_by_voice(utterance)


def is_strict_draft_confirm(utterance: str) -> bool:
    """True ONLY if utterance is essentially just a confirm phrase (no revision/extra clauses).

    Prevents 'yes but change it to X' or 'ok add please' from being treated as a confirm.
    """
    clean = re.sub(r"[.!?,;:\s]+$", "", (utterance or "").strip().lower())
    clean = re.sub(r"^[.!?,;:\s]+", "", clean)
    if not clean:
        return False
    return clean in CONFIRM_WORDS or clean in EXPLICIT_CONFIRM_TOKENS


def is_strict_draft_cancel(utterance: str) -> bool:
    """True ONLY if utterance is essentially just a cancel phrase."""
    clean = re.sub(r"[.!?,;:\s]+$", "", (utterance or "").strip().lower())
    clean = re.sub(r"^[.!?,;:\s]+", "", clean)
    if not clean:
        return False
    return clean in CANCEL_WORDS


def supersede_pending(action_id: str) -> bool:
    return ConfirmationManager.supersede_pending(action_id)


def intercept_confirmation(utterance: str, player=None, speak=None, turn_id: Optional[str] = None) -> Optional[outcome.ActionResult]:
    return ConfirmationManager.intercept_confirmation(utterance, player=player, speak=speak, turn_id=turn_id)


def pending_title() -> str:
    return ConfirmationManager.pending_title()


def get_pending(action_id: Optional[str] = None) -> Optional[PendingAction]:
    return ConfirmationManager.get_pending(action_id=action_id)


def has_active_pending() -> bool:
    return ConfirmationManager.has_active_pending()


def discard_pending(reason: str = "") -> None:
    ConfirmationManager.discard_pending(reason)


def reset_state() -> None:
    ConfirmationManager.reset_state()


def get_recent_execution(tool_name: str, params: Optional[dict] = None, seconds: float = 60.0) -> Optional[PendingAction]:
    return ConfirmationManager.get_recent_execution(tool_name, params=params, seconds=seconds)


def has_recent_execution(tool_name: str, params: Optional[dict] = None, seconds: float = 5.0) -> bool:
    return ConfirmationManager.has_recent_execution(tool_name, params=params, seconds=seconds)


def strip_model_confirmation_phrases(text: str) -> str:
    """Strip redundant model-generated 'say confirm' phrases from assistant speech/output."""
    if not text:
        return ""
    patterns = [
        r"(?:shall\s+i\s+proceed[^\.\?\!]*[\.\?\!]\s*)?(?:please\s+)?say\s+['\"]?confirm['\"]?\s+to\s+(?:proceed|execute)[^\.\?\!]*[\.\?\!]?",
        r"(?:please\s+)?say\s+['\"]?confirm['\"]?\s+to\s+(?:proceed|execute)[^\.\?\!]*[\.\?\!]?",
        r"(?:please\s+)?say\s+['\"]?confirm['\"]?\s+or\s+['\"]?no['\"]?\s+to\s+cancel[^\.\?\!]*[\.\?\!]?",
        r"(?:please\s+)?say\s+['\"]?confirm['\"]?\s+whenever\s+you\s+are\s+ready[^\.\?\!]*[\.\?\!]?",
        r"(?:please\s+)?say\s+['\"]?confirm['\"]?\s+to\s+[^\.\?\!]*[\.\?\!]?",
        r"shall\s+i\s+proceed\s+with\s+[^\.\?\!]*\?",
    ]
    cleaned = text
    for p in patterns:
        cleaned = re.sub(p, "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned


_ui_confirm_lock = threading.Lock()
_ui_confirm_event: Optional[threading.Event] = None
_ui_confirm_result: bool = False


def resolve_ui_confirm(accepted: bool) -> bool:
    """Resolve an active synchronous UI confirmation request (called from Qt banner)."""
    global _ui_confirm_result
    with _ui_confirm_lock:
        ev = _ui_confirm_event
        if ev is None:
            return False
        _ui_confirm_result = bool(accepted)
        ev.set()
        return True


def request_ui_confirm(
    title: str,
    detail: str,
    tier: str = "MEDIUM",
    timeout_s: float = 30.0,
    player: Any = None,
) -> bool:
    """Show the on-screen ConfirmBanner and block synchronously until user responds or timeout (fail-closed)."""
    global _ui_confirm_event, _ui_confirm_result

    show_fn = _show_cb
    if show_fn is None and player is not None:
        if hasattr(player, "show_confirm"):
            show_fn = player.show_confirm
        elif hasattr(player, "_confirm_sig"):
            show_fn = lambda t, d, tr="MEDIUM": player._confirm_sig.emit(str(t)[:120], str(d)[:300], str(tr))

    if show_fn is None:
        return False

    ev = threading.Event()
    with _ui_confirm_lock:
        _ui_confirm_event = ev
        _ui_confirm_result = False

    try:
        try:
            show_fn(str(title)[:120], str(detail)[:300], str(tier))
        except TypeError:
            show_fn(str(title)[:120], str(detail)[:300])
    except Exception:
        with _ui_confirm_lock:
            _ui_confirm_event = None
        return False

    completed = ev.wait(timeout=max(1.0, float(timeout_s)))
    with _ui_confirm_lock:
        res = _ui_confirm_result if completed else False
        _ui_confirm_event = None
        _ui_confirm_result = False
    if not completed and _hide_cb is not None:
        try:
            _hide_cb()
        except Exception:
            pass
    return res

