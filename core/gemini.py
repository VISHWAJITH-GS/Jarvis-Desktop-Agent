"""
One place where the assistant's one-shot Gemini calls are made.

WHY THIS EXISTS
    The live conversation runs on the Live API and is not what this file is
    about. Everything else — reading a screenshot, parsing a flight page,
    turning a request into a shell command, working out which WhatsApp button
    answers a call — was a separate `genai.Client(...)` built at the point of
    use, with the model name written inline. Sixteen files did it, twenty-six
    times, and not one of them set a timeout.

    That is not tidiness, it is three real faults:

    NO TIMEOUT.  The SDK waits forever by default. `gemini-flash-latest` spent
    an afternoon returning 504 DEADLINE_EXCEEDED, and every one of those calls
    became an unbounded hang — measured at ten seconds of silence while a phone
    rang, and worse elsewhere, because nothing was there to give up.

    NO FALLBACK.  One hardcoded alias meant that when that alias was unwell,
    the feature was simply gone. A ladder costs nothing when the first rung
    works and saves the feature when it does not.

    NO SINGLE PLACE TO CHANGE.  A new model release meant editing sixteen files
    and hoping none were missed.

THE LIVE MODEL DOES THIS WORK, AND IT LEADS THE LADDER
    Not the user's conversation — a separate, throwaway session per call, so
    nothing a plugin asks is ever heard by the person at the microphone.

    It leads because of quota. This is a voice assistant; the Live API is the
    dependency it already has, and it draws on a different pool from the text
    models. On the free tier it is the TEXT pool that runs out, and when it does
    every side call fails and the feature behind it dies with it. Putting Live
    first means ordinary use stops spending the pool that runs dry.

    The reply arrives through output_transcription, because these models refuse
    response_modalities=["TEXT"] with a 1007 — they only speak. That sounds
    fatal for structured output and is not: the transcription is the model's own
    text of what it said, and it returned "Mum ❤ click here for contact info",
    indented Python inside markdown fences, and src/utils/helpers_v2.py
    character for character.

    It cannot carry grounding metadata, so grounded web search stays on REST.

THE LADDER, MEASURED
    Live, one throwaway session:
        connect                     0.24s
        short structured JSON       1.7 - 2.8s
        2300 characters of code     3.39s, not truncated
        three concurrent sessions   all fine, 4.77s wall clock
    REST text models, same prompt, same afternoon:
        gemini-2.5-flash-lite       0.76s   ...then 429, quota exhausted
        gemini-2.5-flash            0.80s   ...then 429
        gemini-flash-lite-latest    2.58s
        gemini-flash-latest         504, every time
    So REST is two to four times quicker while it lasts, and the whole point of
    the ladder is that it does not last. Pinned REST names sit behind Live;
    rolling `-latest` aliases sit behind those, because they were the ones
    having a bad day.

    Where the answer depends only on stable input, cache it and neither pool is
    touched twice: `plugins/_whatsapp_core.py` is the worked example — one
    request per WhatsApp language for the lifetime of the install.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
import time
import threading
from pathlib import Path
from typing import Any, Optional

if getattr(sys, "frozen", False):
    _BASE = Path(sys.executable).parent
else:
    _BASE = Path(__file__).resolve().parent.parent

_KEY_FILE = _BASE / "config" / "api_keys.json"

# Ladders, tried left to right. Change a model HERE and the whole app follows.
FAST = "fast"  # short classification, extraction, one-line decisions
SMART = "smart"  # reasoning, generation, long documents, images
SEARCH = "search"  # grounded search — REST only, see below

# A rung that means "ask the Live model instead", through a short throwaway
# session rather than the REST text API.
#
# WHY IT LEADS
#     This is a voice assistant: the Live API is the dependency it already has,
#     and it draws on a DIFFERENT quota pool from the text models. On the free
#     tier the text pool is the one that runs out — an afternoon of ordinary use
#     exhausts it, and when it does, every one of these side calls fails and the
#     feature behind it dies. The Live pool is untouched by that.
#
# WHAT IT COSTS, MEASURED
#     connect                      0.24s
#     short structured JSON        1.7 - 2.8s   (REST: 0.76s)
#     2300 characters of code      3.39s, not truncated
#     three concurrent sessions    all fine, 4.77s wall clock
#     So it is two to four times slower than REST when REST is available, and
#     infinitely faster than REST when REST is out of quota.
#
# THE THING WORTH KNOWING
#     These models only speak — response_modalities=["TEXT"] is refused with a
#     1007. The reply comes back through output_transcription, which sounds like
#     it would mangle anything structured. It does not: it is the model's own
#     text of what it said, and it survived "Mum ❤ click here for contact info",
#     indented Python inside markdown fences, and src/utils/helpers_v2.py
#     character for character. That is what makes this usable at all.
#
#     What it cannot carry is grounding metadata, so grounded web search stays
#     on REST — see SEARCH.
#
#     What it cannot ACCEPT is recorded audio. A Live session takes sound through
#     realtimeInput, frame by frame, as it is spoken; a finished audio file
#     handed to it as client content comes back as
#     "1008 Operation is not implemented, or supported, or enabled". That is a
#     capability boundary rather than an outage, so it is not something the
#     cooldown should learn — resting this rung for six hours because one caller
#     sent a sound file would take the quota-preserving lead rung away from every
#     text call in the app. `call()` simply does not offer it audio. See
#     `_carries_recording`.
LIVE = "live"

# A rung that means "ask a provider from providers/ instead" — a local model, or
# another vendor's API. The id after the prefix is whatever the settings panel
# stored, so the cooldown machinery below treats it exactly like a model name
# and rests it on quota, absence or silence without knowing what it is.
#
# WHY THIS IS WORTH HAVING EVEN FOR PEOPLE WHO LIKE GEMINI
#     Gemini's Live quota and its text quota are separate pools, and on the free
#     tier it is the TEXT pool that runs out first. When it does, the
#     conversation carries on while document reading, screen reasoning, code
#     generation and every other one-shot call in the app stops working. Pointing
#     only those at a second model — without touching the voice, the latency of
#     the conversation, or anything the user hears — is the cheapest useful thing
#     the providers folder does.
PROVIDER_PREFIX = "prov:"

# Every model this key can reach, in the order to try them. A rung that runs
# out of quota is skipped for a while and the next one answers — which is the
# whole point: one model a day means one daily limit, a ladder means the sum of
# them. Names verified against the live model list rather than guessed.
# Order is measured, not assumed. Timed against this key, same prompt:
#     gemini-3.5-flash-lite      0.56s      gemini-2.5-flash        0.67s
#     gemini-3.1-flash-lite      0.60s      gemini-2.5-flash-lite   0.74s
#     gemini-flash-lite-latest   0.60s      gemini-3.5-flash        1.13s
#     gemini-3-flash-preview     504, after 14.7s of waiting
#     gemini-3.6-flash           504, after 12.0s
#     gemini-flash-latest        503 UNAVAILABLE
# The three that fail sit at the BOTTOM rather than being deleted: they are
# real quota when they are healthy, and a rung that is down is set aside by the
# cooldown after one attempt instead of being paid for on every call.
_LADDERS = {
    FAST: (
        LIVE,
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-flash-lite-latest",
        "gemini-2.5-flash",
        "gemini-3.5-flash",
        "gemini-3.6-flash",
        "gemini-3-flash-preview",
    ),
    SMART: (
        LIVE,
        "gemini-2.5-flash",
        "gemini-3.5-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemini-3.6-flash",
        "gemini-3-flash-preview",
        "gemini-flash-latest",
    ),
    # Grounded search needs response.candidates[...].grounding_metadata, which a
    # Live turn does not produce. REST only, and it says so rather than silently
    # returning an answer with no sources behind it.
    SEARCH: ("gemini-2.5-flash", "gemini-3.5-flash", "gemini-flash-latest"),
}

# The conversation's own model, and ONE careful fallback behind it.
#
# Deliberately not a long ladder. The Live quota is not the one that runs out —
# the text models are — and Live models are not interchangeable the way text
# models are: they differ in which config fields they accept and in what they
# can do, so falling through a list of them risks connecting to something that
# behaves like a different assistant. The key also offers transcribe-live,
# live-translate and a robotics streaming model, none of which are assistants
# at all.
#
# So there are two: the current one, and the native-audio model this assistant
# used before it, which is known to work here. A mismatch in config is already
# survivable — the connect loop drops the tuning and proactive-audio fields and
# reconnects when the server rejects them.
LIVE_MODELS = (
    "models/gemini-3.1-flash-live-preview",
    "models/gemini-2.5-flash-native-audio-preview-12-2025",
)

# The Live model to use for one-shot calls. main.py owns the real one; this is
# only the fallback for when this module is imported without it (tests).
_LIVE_FALLBACK = "models/gemini-3.1-flash-live-preview"

# How many one-shot Live sessions may exist at once.
#
# THE USER'S CONVERSATION OUTRANKS EVERY SIDE CALL.
# Nothing here can reach the microphone or the speaker — main.py has exactly one
# `.receive()` and it is bound to its own session, and audio only reaches the
# speaker through that one loop — so a side call cannot answer the user or talk
# over the reply. Verified alongside a live main session: four side calls fired
# while it was connected, each got its own answer, and the main session replied
# correctly both before and after with no errors.
#
# What a side call CAN do is take up a concurrent-session slot. That is the one
# way it could hurt the conversation, so it is capped, and a call that cannot
# get a slot quickly does not queue behind the others — it falls to the REST
# rung, which is what the ladder is for.
# Three, from the measurement: four side calls plus the conversation ran
# together without complaint, so three leaves the conversation a slot in hand
# while still covering any burst this app actually produces — tool calls run one
# after another, and the screen agent's loop is sequential.
_LIVE_SLOTS = threading.BoundedSemaphore(3)
_LIVE_SLOT_WAIT = 3.0

_ONE_SHOT_SYSTEM = (
    "You are a data-processing function, not an assistant and not in a "
    "conversation. There is no person listening to you. Produce exactly the "
    "output the request asks for and nothing else: no greeting, no "
    "acknowledgement, no 'Understood', no explanation, no closing remark, no "
    "restating of the question. If the request asks for JSON, emit only the "
    "JSON. If it asks for code, emit only the code. If it asks for one word, "
    "emit that one word. Preserve the exact spelling, punctuation, capitals "
    "and whitespace of anything you are asked to copy or return."
)

# Milliseconds. Not a preference: the API rejects anything under ten seconds
# with "Minimum allowed deadline is 10s", so this is the tightest bound it will
# accept. Callers with a long job (a whole document, a big image) pass more.
DEFAULT_TIMEOUT_MS = 10_000
MIN_TIMEOUT_MS = 10_000

_key_lock = threading.Lock()
_cached_key: str | None = None

# A rung that answered 429 is out of quota, and on the free tier it will stay
# that way for a while. Retrying it on every single call is a wasted round trip
# in front of every request the assistant makes — measured on this key, the
# lite rung was 429ing continuously, so every call was paying for it before
# reaching the model that could actually answer. Remembering that for a few
# minutes turns the ladder from a cost into a saving.
_COOLDOWN_SECONDS = 300
# A model that does not exist, or that this key may not use, is not coming back
# in five minutes. Retrying it on every call is a wasted round trip in front of
# everything the assistant does, so it is set aside for the session instead.
_GONE_SECONDS = 6 * 60 * 60
# Overloaded or timing out. Usually passes, so a shorter rest than "gone" —
# but long enough that the fourteen-second wait is paid once, not repeatedly.
_UNAVAILABLE_SECONDS = 30 * 60
_cooldown: dict[str, float] = {}
_cool_lock = threading.Lock()


def _cool(model: str, seconds: float = _COOLDOWN_SECONDS) -> None:
    with _cool_lock:
        _cooldown[model] = time.monotonic() + seconds


def is_quota_error(err: str) -> bool:
    return "429" in err or "RESOURCE_EXHAUSTED" in err


def is_unavailable_error(err: str) -> bool:
    """The model is up but not answering — overloaded, or a deadline expired.

    Worth its own case because of what it costs: a 504 from one of these took
    fourteen seconds to arrive. Retrying that on every call puts the wait in
    front of everything the assistant does, so a rung that times out is rested
    like an exhausted one — for less long, since it is usually passing.
    """
    low = err.lower()
    return "503" in err or "504" in err or "unavailable" in low or "deadline_exceeded" in low


def is_transient_error(err: str) -> bool:
    """Network drop, keepalive timeout, 1011, or temporary deadline."""
    low = str(err).lower()
    return (
        is_unavailable_error(err)
        or "1011" in err
        or "keepalive" in low
        or "ping timeout" in low
        or "connection reset" in low
        or "timed out" in low
    )


def is_gone_error(err: str) -> bool:
    """The model is not there, or not ours to use — a different thing from busy."""
    low = err.lower()
    return "404" in err or "not found" in low or "is not supported" in low or "permission" in low or "403" in err


def is_auth_error(err: str) -> bool:
    """Invalid or expired API key."""
    low = err.lower()
    return (
        "api key not valid" in low
        or "api_key_invalid" in low
        or "api key expired" in low
        or "invalid_argument: api key" in low
        or "invalid api key" in low
    )


def live_model() -> str:
    """The Live model to open the conversation with: the first rung that is not
    resting. If every one is resting the ladder is used from the top anyway —
    refusing to connect at all is never the better answer."""
    for m in LIVE_MODELS:
        if not _cooling(m):
            return m
    return LIVE_MODELS[0]


def note_live_failure(model: str, err: str) -> bool:
    """Record why a Live model failed. True when it is worth trying the next.

    Only quota and availability move the ladder along. A bad API key or a
    dropped network is not the model's fault, and stepping down the ladder for
    those would work through every model and reach the same wall four times.
    """
    if is_quota_error(err):
        _cool(model, _COOLDOWN_SECONDS)
        print(f"[Gemini] Live model {model} is out of quota — switching for {_COOLDOWN_SECONDS // 60} minutes.")
        return True
    if is_gone_error(err):
        _cool(model, _GONE_SECONDS)
        print(f"[Gemini] Live model {model} is unavailable to this key — setting it aside.")
        return True
    return False


def _cooling(model: str) -> bool:
    with _cool_lock:
        until = _cooldown.get(model, 0.0)
        if until and time.monotonic() < until:
            return True
        _cooldown.pop(model, None)
        return False


def is_cooling(model_or_tier: str = SMART) -> bool:
    """Return True if the specified model, or all models in a ladder tier, are currently cooling."""
    ladder = _LADDERS.get(model_or_tier)
    if ladder:
        non_live = [m for m in ladder if m != LIVE]
        return bool(non_live and all(_cooling(m) for m in non_live))
    return _cooling(model_or_tier)


def api_key(refresh: bool = False) -> str:
    """The Gemini key from keyring / config. Cached; never raises."""
    global _cached_key
    with _key_lock:
        if _cached_key is not None and not refresh:
            return _cached_key
        try:
            from memory.config_manager import get_gemini_key

            _cached_key = get_gemini_key() or ""
        except Exception:
            try:
                data = json.loads(_KEY_FILE.read_text(encoding="utf-8"))
                _cached_key = str(data.get("gemini_api_key") or "")
            except Exception:
                _cached_key = ""
        return _cached_key


def client(timeout_ms: int = DEFAULT_TIMEOUT_MS, key: str = ""):
    """A configured genai.Client with a deadline on it. Raises if there is no
    key, because a caller that cannot work without one should say so."""
    from google import genai
    from google.genai import types as gtypes

    key = key or api_key()
    if not key:
        raise RuntimeError("no Gemini API key is configured")
    return genai.Client(
        api_key=key,
        http_options=gtypes.HttpOptions(timeout=max(MIN_TIMEOUT_MS, int(timeout_ms))),
    )


class _Reply:
    """What a Live turn hands back, shaped like the REST response's `.text` so
    every existing call site keeps working unchanged."""

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


def _live_model() -> str:
    """Whatever main.py is running, so upgrading the assistant upgrades this."""
    return getattr(sys.modules.get("main"), "LIVE_MODEL", None) or _LIVE_FALLBACK


def _to_live_parts(contents) -> list:
    """REST `contents` -> Live `parts`. Accepts a bare string, a list of
    strings, and the SDK's Part objects (which is how every image is passed
    here), because those are the three shapes the call sites actually use."""
    import base64

    items = contents if isinstance(contents, (list, tuple)) else [contents]
    parts: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, str):
            parts.append({"text": item})
            continue
        blob = getattr(item, "inline_data", None)
        if blob is not None:
            data = getattr(blob, "data", None)
            mime = getattr(blob, "mime_type", None) or "application/octet-stream"
            if isinstance(data, bytes):
                data = base64.b64encode(data).decode("ascii")
            parts.append({"inline_data": {"mime_type": mime, "data": data}})
            continue
        txt = getattr(item, "text", None)
        if txt:
            parts.append({"text": txt})
            continue
        if isinstance(item, dict):
            parts.append(item)
    return parts


def _carries_recording(contents) -> bool:
    """True when the request holds a sound or video file rather than text or a
    still image.

    Two rungs of the ladder cannot take one, for reasons that are permanent
    rather than temporary, so neither should be asked:

      LIVE     answers a recording with 1008 "not implemented, or supported, or
               enabled" — it wants audio streamed through realtimeInput, not a
               finished file in a turn. Measured: about 1.5s spent connecting a
               session that was always going to refuse, paid on EVERY such call,
               because the message matches none of the cooldown patterns and
               therefore nothing is ever learned from it.

      prov:    `providers.llm_openai.parts_to_openai` turns every inline_data
               payload into an `image_url` data URI, which is right for the
               images this app actually sends and wrong for a sound file. The
               endpoint would reject it, or — worse — accept it and describe
               nothing.

    Still images are deliberately NOT included: they are what the vision path
    sends, both rungs handle them, and excluding them would undo the feature
    this ladder was built around.

    Costs nothing on the calls that already exist. Every one of them passes a
    string or a list holding text and at most one image, so this returns on the
    first isinstance check or after one short loop.
    """
    if isinstance(contents, str):
        return False
    items = contents if isinstance(contents, (list, tuple)) else [contents]
    for item in items:
        if isinstance(item, str):
            continue
        mime = None
        blob = getattr(item, "inline_data", None)
        if blob is not None:
            mime = getattr(blob, "mime_type", None)
        elif isinstance(item, dict):
            mime = item.get("mime_type") or item.get("mimeType")
            if not mime:
                inline = item.get("inline_data") or item.get("inlineData")
                if isinstance(inline, dict):
                    mime = inline.get("mime_type") or inline.get("mimeType")
        if isinstance(mime, str) and mime.startswith(("audio/", "video/")):
            return True
    return False


def _normalize_genai_contents(contents):
    """Ensure raw dicts like {"data": bytes, "mime_type": ...} become types.Part objects."""
    if isinstance(contents, str):
        return contents
    try:
        from google.genai import types as gtypes
    except Exception:
        return contents
    items = contents if isinstance(contents, (list, tuple)) else [contents]
    out = []
    for item in items:
        if isinstance(item, dict) and "data" in item and "mime_type" in item:
            data_bytes = item["data"] if isinstance(item["data"], bytes) else str(item["data"]).encode("utf-8")
            out.append(gtypes.Part.from_bytes(data=data_bytes, mime_type=item["mime_type"]))
        elif isinstance(item, dict) and "text" in item and len(item) == 1:
            out.append(gtypes.Part.from_text(text=item["text"]))
        else:
            out.append(item)
    return out


async def _live_turn(parts: list, system: str, key: str, timeout_s: float, client=None) -> str:
    from google import genai
    from google.genai import types as gtypes

    cl = client if client is not None else genai.Client(api_key=key, http_options={"api_version": "v1beta"})
    # Silence the persona, or it answers instead of complying.
    #
    # These are conversational models and they behave like it: asked "Reply with
    # one word: ok" a Live turn came back with "Understood." — it treated the
    # instruction as something to acknowledge rather than something to do. The
    # REST models do not, because nobody ever taught them to be in a
    # conversation. Every call through this module wants a value, not a reply,
    # so the session is told what it is before it is told what to do.
    kwargs = {
        "response_modalities": ["AUDIO"],
        "output_audio_transcription": {},
        "system_instruction": _ONE_SHOT_SYSTEM + (f"\n\n{system}" if system else ""),
    }

    cm = cl.aio.live.connect(model=_live_model(), config=gtypes.LiveConnectConfig(**kwargs))
    session = await asyncio.wait_for(cm.__aenter__(), 30)
    try:
        await session.send_client_content(turns={"role": "user", "parts": parts}, turn_complete=True)
        chunks: list[str] = []

        async def drain():
            async for resp in session.receive():
                sc = getattr(resp, "server_content", None)
                if sc and sc.output_transcription and sc.output_transcription.text:
                    chunks.append(sc.output_transcription.text)

        await asyncio.wait_for(drain(), timeout=timeout_s)
        # The transcription can trail the audio turn by a beat; a short second
        # drain stops a reply being cut mid-token. chat_takeover learned this
        # the same way and for the same reason.
        try:
            await asyncio.wait_for(drain(), timeout=1.5)
        except asyncio.TimeoutError:
            pass
        return "".join(chunks).strip()
    finally:
        try:
            await cm.__aexit__(None, None, None)
        except Exception:
            pass


_worker_rr_lock = threading.Lock()
_worker_rr_idx = 0


def get_worker_key() -> tuple[str, str]:
    """Round-robin between worker_1 and worker_2 API keys for background tasks."""
    global _worker_rr_idx
    from memory.config_manager import get_gemini_worker_key_1, get_gemini_worker_key_2
    with _worker_rr_lock:
        idx = _worker_rr_idx % 2
        _worker_rr_idx += 1
    if idx == 0:
        return "worker_1", get_gemini_worker_key_1()
    return "worker_2", get_gemini_worker_key_2()


def _resolve_key_role(resolved_key: Optional[str]) -> str:
    """Map an API key string to 'main', 'worker_1', or 'worker_2'."""
    if not resolved_key:
        return "main"
    try:
        from memory.config_manager import get_gemini_key_pool
        pool = get_gemini_key_pool()
        k_main = pool.get("main", "")
        k_w1 = pool.get("worker_1", "")
        k_w2 = pool.get("worker_2", "")
        if k_w1 and resolved_key == k_w1 and k_w1 != k_main:
            return "worker_1"
        if k_w2 and resolved_key == k_w2 and k_w2 != k_main:
            return "worker_2"
    except Exception:
        pass
    return "main"


def _live_call(contents, config, timeout_ms: int, key: str, client=None):
    """One throwaway Live session, run on its own loop in its own thread.

    A dedicated thread rather than asyncio.run() on the caller's: these are
    invoked from plugin executor threads, from UI worker threads and from
    main.py's own event loop, and asyncio.run() inside a thread that already has
    a running loop raises. Its own thread has no loop to collide with, wherever
    it was called from.

    Reconnecting costs 0.24s, so nothing is kept alive between calls — no
    session lifetime cap to manage, no GoAway to handle, no shared state.
    """
    system = ""
    if config is not None:
        system = (
            getattr(config, "system_instruction", None)
            or (config.get("system_instruction") if isinstance(config, dict) else "")
            or ""
        )

    parts = _to_live_parts(contents)
    if not parts:
        return None

    if not _LIVE_SLOTS.acquire(timeout=_LIVE_SLOT_WAIT):
        # Every slot is busy. Do not wait it out: falling to REST costs less
        # than holding a session the user's conversation might want.
        raise RuntimeError("no free Live slot — leaving them for the conversation")

    box: dict = {}

    def runner():
        try:
            box["text"] = asyncio.run(
                _live_turn(parts, str(system), key, max(10.0, timeout_ms / 1000.0), client=client)
            )
        except BaseException as e:  # noqa: BLE001
            box["error"] = e

    try:
        th = threading.Thread(target=runner, daemon=True, name="gemini-live-oneshot")
        th.start()
        th.join(timeout=max(15.0, timeout_ms / 1000.0 + 20.0))
    finally:
        _LIVE_SLOTS.release()
    if "error" in box:
        raise box["error"]
    text = box.get("text")
    return _Reply(text) if text else None


# ─────────────────────────────────────────────────────────────────────────────
#  The provider rung
# ─────────────────────────────────────────────────────────────────────────────
# Everything below is inert on an install that has not configured a provider:
# `_provider_rungs()` reads one key out of the config the app already loads and
# returns an empty tuple, and the `providers` package is never imported. That is
# the whole cost of this feature to somebody who does not use it.
# The settings, cached against the config file's modification time.
#
# The first version of this read the config on every call, which is a JSON parse
# on the hottest path in the module — measured at 143 microseconds per call, paid
# by every one-shot request in the app whether or not a provider exists. An mtime
# check is a stat, and it invalidates itself the moment the panel writes, so
# nothing has to remember to tell this module that a setting changed.
_prov_cache: tuple[float, str, bool] = (-1.0, "", False)
_prov_lock = threading.Lock()


def _provider_settings() -> tuple[str, bool]:
    """(provider id or '', try it before Gemini). Cached against config file mtime."""
    global _prov_cache
    try:
        mtime = _KEY_FILE.stat().st_mtime
    except OSError:
        return "", False

    with _prov_lock:
        if _prov_cache[0] == mtime:
            return _prov_cache[1], _prov_cache[2]

    try:
        from memory.config_manager import (
            get_provider_fallback_enabled,
            get_sidecar_first,
            get_sidecar_provider,
        )

        if not get_provider_fallback_enabled():
            pid, first = "", False
        else:
            pid = (get_sidecar_provider() or "").strip()
            first = bool(get_sidecar_first())
    except Exception:
        pid, first = "", False

    with _prov_lock:
        _prov_cache = (mtime, pid, first)
    return pid, first


def _provider_rungs(tier: str) -> tuple[str, ...]:
    """Return provider rungs if fallback is enabled by user and configured."""
    pid, _ = _provider_settings()
    return (PROVIDER_PREFIX + pid,) if pid else ()


def _provider_first() -> bool:
    _, first = _provider_settings()
    return first


def _to_openai_messages(contents, config) -> tuple[list[dict], Optional[float]]:
    """REST `contents` -> OpenAI `messages`, with the system instruction split
    out of the config where one was given.

    Deliberately shares `providers.llm_openai.parts_to_openai` rather than
    re-deriving the image shape here: there is exactly one correct way to turn
    this app's `inline_data` payloads into a data URI, and two copies of it will
    not stay the same.
    """
    from providers.llm_openai import parts_to_openai

    system = ""
    temperature = None
    if config is not None:
        si = getattr(config, "system_instruction", None) or (
            config.get("system_instruction") if isinstance(config, dict) else None
        )
        if si:
            system = si if isinstance(si, str) else str(si)
        t = getattr(config, "temperature", None) if not isinstance(config, dict) else config.get("temperature")
        if t is not None:
            temperature = float(t)

    items = contents if isinstance(contents, (list, tuple)) else [contents]
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": parts_to_openai(list(items))})
    return messages, temperature


def _provider_call(model: str, contents, config, timeout_ms: int):
    """Call alternative/local LLM provider, enforcing English-only instruction."""
    from memory.config_manager import get_provider_fallback_enabled, get_provider_config

    if not get_provider_fallback_enabled():
        raise RuntimeError("Provider fallback is disabled in config.")
    pid = model.removeprefix(PROVIDER_PREFIX)
    cfg = get_provider_config(pid)
    from providers import registry

    builder = getattr(registry, "build", None) or getattr(registry, "load", None)
    if not callable(builder):
        raise RuntimeError("Provider builder not available.")
    prov = builder(pid, cfg)
    if not prov:
        raise RuntimeError(f"Provider '{pid}' could not be loaded.")
    messages, temperature = _to_openai_messages(contents, config)

    # Universal English-only instruction injection
    english_rule = (
        "Always understand the user as speaking English and always reply in English only, "
        "never in any other language, even if the user's words are misheard or the content contains other languages."
    )
    has_sys = False
    for m in messages:
        if m.get("role") == "system":
            m["content"] = str(m.get("content", "")) + "\n\n" + english_rule
            has_sys = True
            break
    if not has_sys:
        messages.insert(0, {"role": "system", "content": english_rule})

    timeout_s = max(1.0, timeout_ms / 1000.0)
    text, _ = prov.complete(messages, timeout=timeout_s, temperature=temperature)
    return _Reply(text)


def _emit_success_telemetry(
    model_label: str,
    route_label: str,
    latency_s: float,
    tier: str,
    key_role: str,
    key_index: Optional[int] = None,
    pool: str = "",
) -> None:
    try:
        from core.telemetry_service import get_event_bus

        bus = get_event_bus()
        bus.record_model_benchmark(model_label, latency_s, True, tier)
        bus.emit_event("ROUTE", f"route -> {route_label}", level="info")
        bus.emit_response_perf(
            model=model_label,
            latency_ms=latency_s * 1000,
            key_role=key_role,
            key_index=key_index,
            pool=pool,
        )
    except Exception:
        pass


def _emit_failure_telemetry(model_label: str, latency_s: float, tier: str, safe_err: str) -> None:
    try:
        from core.telemetry_service import get_event_bus

        bus = get_event_bus()
        bus.record_model_benchmark(model_label, latency_s, False, tier)
        bus.emit_event("FAULT", f"{model_label} failed: {safe_err[:80]}", level="error")
        bus.emit_error(f"Google Gemini rejected the request: {safe_err[:100]}")
    except Exception:
        pass


def _role_to_prefer_index(key_role: str) -> Optional[int]:
    kr = (key_role or "").strip().lower()
    if kr == "main":
        return 0
    if kr == "worker_1":
        return 1
    if kr == "worker_2":
        return 2
    return None


def _index_to_key_role(idx: Optional[int], resolved_role: str = "") -> str:
    if resolved_role:
        return resolved_role
    if idx == 0:
        return "main"
    if idx == 1:
        return "worker_1"
    if idx == 2:
        return "worker_2"
    return "main"


def call(
    contents,
    tier: str = FAST,
    config=None,
    timeout_ms: int = DEFAULT_TIMEOUT_MS,
    key: str = "",
    provider: str = "",
    allow_live: bool = True,
    key_role: str = "",
):
    """Run one generation, walking the ladder until one answers.

    Returns the SDK's own response object, so callers that need more than the
    text — grounding metadata, candidates, usage — still get it. Returns None
    when every model on the ladder failed; the reason for each is printed, since
    a silent None during a session nobody can debug is how the original problem
    stayed hidden.
    """
    ladder = _LADDERS.get(tier)
    if ladder is None:
        ladder = (tier,) + tuple(m for m in _LADDERS[SMART] if m != tier)

    resolved_role = ""
    if not key and not key_role:
        tname = threading.current_thread().name.lower()
        if any(tag in tname for tag in ("task", "worker", "routine", "proactive", "monitor")):
            key_role = "worker"
    if key_role:
        resolved_role = key_role.strip().lower()

    # A configured provider joins the ladder — behind Gemini by default, in
    # front of it when the user has asked for that. One config read; on an
    # install with no provider this is an empty tuple and nothing changes.
    rungs = _provider_rungs(tier)
    if rungs:
        ladder = (rungs + tuple(ladder)) if _provider_first() else (tuple(ladder) + rungs)

    # A service the caller chose for THIS job — dev_agent's coding model — goes
    # in front of everything, because somebody picked it on purpose. The rest
    # of the ladder stays behind it, so a service that is down still ends in an
    # answer rather than in nothing.
    if provider:
        chosen = PROVIDER_PREFIX + provider
        rungs = (chosen,) + tuple(r for r in rungs if r != chosen)
        ladder = (chosen,) + tuple(m for m in ladder if m != chosen)

    from core.key_pool import get_key_pool

    pool = get_key_pool()
    explicit_key = key or ("" if pool.size > 0 else api_key())
    has_gemini_keys = bool(explicit_key) or pool.size > 0

    if not has_gemini_keys:
        # A provider does not need a Gemini key. Before this, a missing key
        # meant every one-shot call in the app failed — which is exactly the
        # situation somebody configuring another provider is trying to leave.
        if not rungs:
            print("[Gemini] no Gemini API key is configured")
            return None
        ladder = rungs

    # LIVE WebSocket audio turn does not support structured JSON or recordings
    is_json_request = not allow_live or (
        config is not None
        and (
            getattr(config, "response_mime_type", None) == "application/json"
            or (isinstance(config, dict) and config.get("response_mime_type") == "application/json")
        )
    )
    if is_json_request:
        ladder = tuple(m for m in ladder if m != LIVE)

    # A recording can only be read by the REST models. Dropping the two rungs
    # that cannot take one is not a fallback — it is declining to make a request
    # whose answer is already known, and it is why nothing has to be cooled down
    # afterwards. Text and images are untouched by this: `_carries_recording`
    # returns False for every call site that existed before it.
    if _carries_recording(contents):
        ladder = tuple(m for m in ladder if m != LIVE and not m.startswith(PROVIDER_PREFIX))
        if not ladder:
            print("[Gemini] nothing on this ladder can read a recording")
            return None

    prefer_idx = _role_to_prefer_index(resolved_role)
    tried = [m for m in ladder if not _cooling(m)] or list(ladder)
    for model in tried:
        if model.startswith(PROVIDER_PREFIX):
            _t0 = time.monotonic()
            try:
                res = _provider_call(model, contents, config, timeout_ms)
                _emit_success_telemetry(
                    model,
                    model,
                    time.monotonic() - _t0,
                    tier,
                    resolved_role or "main",
                    pool="provider",
                )
                return res
            except Exception as e:
                msg = pool.redact(str(e))
                _emit_failure_telemetry(model, time.monotonic() - _t0, tier, msg)
                if is_quota_error(msg):
                    _cool(model)
                    print(f"[Gemini] {model}: out of quota — skipping it for {_COOLDOWN_SECONDS // 60} minutes")
                elif is_gone_error(msg):
                    _cool(model, _GONE_SECONDS)
                    print(f"[Gemini] {model}: unavailable — set aside")
                elif is_unavailable_error(msg):
                    _cool(model, _UNAVAILABLE_SECONDS)
                    print(f"[Gemini] {model}: not answering — resting it for {_UNAVAILABLE_SECONDS // 60} minutes")
                else:
                    print(f"[Gemini] {model}: {type(e).__name__}: {msg[:140]}")
            continue

        pool_name = "live" if model == LIVE else "rest"
        model_key = _live_model() if model == LIVE else model

        if explicit_key:
            # Caller provided an explicit key override (or test mock without KeyPool)
            _t0 = time.monotonic()
            try:
                if model == LIVE:
                    reply = _live_call(contents, config, timeout_ms, explicit_key)
                    if reply is not None:
                        _emit_success_telemetry(
                            "gemini-live",
                            "Google Gemini Live",
                            time.monotonic() - _t0,
                            tier,
                            resolved_role or _resolve_key_role(explicit_key),
                            pool="live",
                        )
                        return reply
                    raise RuntimeError("the Live turn came back empty")
                cl = client(timeout_ms=timeout_ms, key=explicit_key)
                kwargs = {"model": model, "contents": _normalize_genai_contents(contents)}
                if config is not None:
                    kwargs["config"] = config
                resp = cl.models.generate_content(**kwargs)
                _emit_success_telemetry(
                    model,
                    f"Google Gemini {model}",
                    time.monotonic() - _t0,
                    tier,
                    resolved_role or _resolve_key_role(explicit_key),
                    pool="rest",
                )
                return resp
            except Exception as e:
                msg = pool.redact(str(e))
                _emit_failure_telemetry(model, time.monotonic() - _t0, tier, msg)
                if is_quota_error(msg):
                    _cool(model)
                    print(f"[Gemini] {model}: out of quota — skipping it for {_COOLDOWN_SECONDS // 60} minutes")
                elif is_gone_error(msg):
                    _cool(model, _GONE_SECONDS)
                    print(f"[Gemini] {model}: unavailable to this key — set aside")
                elif is_unavailable_error(msg):
                    _cool(model, _UNAVAILABLE_SECONDS)
                    print(f"[Gemini] {model}: not answering — resting it for {_UNAVAILABLE_SECONDS // 60} minutes")
                else:
                    print(f"[Gemini] {model}: {type(e).__name__}: {msg[:140]}")
            continue

        # KeyPool round-robin: exhaust healthy keys on the SAME model rung before stepping down.
        tried_indices: set[int] = set()
        max_attempts = max(1, pool.size)
        cur_prefer = prefer_idx
        for _ in range(max_attempts):
            picked = pool.next_key(model_key, pool_name, prefer=cur_prefer)
            if picked is None:
                break
            idx, resolved_key = picked
            if idx in tried_indices:
                break
            tried_indices.add(idx)
            cur_prefer = None  # if preferred key fails, allow fallback to other healthy keys

            _t0 = time.monotonic()
            try:
                if model == LIVE:
                    live_cl = pool.get_client(idx, timeout_ms=timeout_ms, api_version="v1beta")
                    reply = _live_call(contents, config, timeout_ms, resolved_key, client=live_cl)
                    if reply is not None:
                        pool.report_success(idx, model_key, pool_name)
                        _emit_success_telemetry(
                            "gemini-live",
                            "Google Gemini Live",
                            time.monotonic() - _t0,
                            tier,
                            _index_to_key_role(idx, resolved_role),
                            key_index=idx,
                            pool=pool_name,
                        )
                        return reply
                    raise RuntimeError("the Live turn came back empty")

                cl = pool.get_client(idx, timeout_ms=timeout_ms)
                kwargs = {"model": model, "contents": _normalize_genai_contents(contents)}
                if config is not None:
                    kwargs["config"] = config
                resp = cl.models.generate_content(**kwargs)
                pool.report_success(idx, model_key, pool_name)
                _emit_success_telemetry(
                    model,
                    f"Google Gemini {model}",
                    time.monotonic() - _t0,
                    tier,
                    _index_to_key_role(idx, resolved_role),
                    key_index=idx,
                    pool=pool_name,
                )
                return resp
            except Exception as e:
                raw_msg = str(e)
                safe_msg = pool.redact(raw_msg)
                _emit_failure_telemetry(model, time.monotonic() - _t0, tier, safe_msg)
                if is_auth_error(raw_msg):
                    pool.report_failure(idx, model_key, pool_name, "auth")
                    print(f"[Gemini] {model} (key #{idx}): auth error — key disabled until config reload")
                    continue
                if is_quota_error(raw_msg):
                    pool.report_failure(idx, model_key, pool_name, "quota")
                    print(f"[Gemini] {model} (key #{idx}): out of quota — trying next healthy key")
                    continue
                if is_unavailable_error(raw_msg):
                    pool.report_failure(idx, model_key, pool_name, "unavailable")
                    print(f"[Gemini] {model} (key #{idx}): not answering — trying next healthy key")
                    continue
                if is_gone_error(raw_msg):
                    _cool(model, _GONE_SECONDS)
                    print(f"[Gemini] {model}: unavailable — set aside")
                    break
                print(f"[Gemini] {model} (key #{idx}): {type(e).__name__}: {safe_msg[:140]}")
                break
    return None


def text(
    contents, tier: str = FAST, config=None, timeout_ms: int = DEFAULT_TIMEOUT_MS, key: str = "", default: str = "", key_role: str = ""
) -> str:
    """`call`, reduced to the reply text. `default` when nothing answered."""
    resp = call(contents, tier=tier, config=config, timeout_ms=timeout_ms, key=key, key_role=key_role)
    if resp is None:
        return default
    return (getattr(resp, "text", None) or "").strip() or default


_THINK_RE = re.compile(r"(?is)<think(?:ing)?>.*?</think(?:ing)?>")
_FENCE_RE = re.compile(r"```(?:json|JSON)?\s*(.*?)```", re.S)


def parse_json(raw: str, default=None):
    """The JSON value in a model's reply, wherever it sits in the text.

    The first version cut from the first "{" to the last "}". For a LIST of
    objects — `[{...}, {...}]`, which is what a quiz, a set of steps or any
    batch of results is — that cut keeps `{...}, {...}`: not JSON, and every
    such reply failed with "Extra data". So did an object followed by a
    sentence that contained a brace.

    Now: reasoning blocks and code fences are removed, and the text is read
    with a real JSON decoder from each "[" or "{" in turn; the first complete
    value wins, and whatever follows it is ignored."""
    if not raw:
        return default
    body = _THINK_RE.sub("", raw)
    candidates = [m.group(1) for m in _FENCE_RE.finditer(body)] + [body]
    decoder = json.JSONDecoder()
    for cand in candidates:
        tried = 0
        for i, ch in enumerate(cand):
            if ch not in "[{":
                continue
            try:
                value, _end = decoder.raw_decode(cand, i)
            except ValueError:
                tried += 1
                if tried > 200:  # a reply that is mostly braces
                    break
                continue
            return value
    return default


def as_json(contents, tier: str = FAST, config=None, timeout_ms: int = DEFAULT_TIMEOUT_MS, key: str = "", default=None, key_role: str = ""):
    """`call`, parsed as JSON, routing strictly to REST models that support
    response_mime_type='application/json' and tolerating markdown fences."""
    cfg = config
    if cfg is None:
        cfg = {"response_mime_type": "application/json"}
    elif isinstance(cfg, dict):
        cfg = dict(cfg)
        cfg.setdefault("response_mime_type", "application/json")
    elif hasattr(cfg, "response_mime_type") and not getattr(cfg, "response_mime_type", None):
        try:
            cfg.response_mime_type = "application/json"
        except Exception:
            pass

    resp = call(contents, tier=tier, config=cfg, timeout_ms=timeout_ms, key=key, allow_live=False, key_role=key_role)
    if resp is None:
        return default
    raw = (getattr(resp, "text", None) or "").strip()
    if not raw:
        return default
    value = parse_json(raw, default=_MISSING)
    if value is _MISSING:
        print(f"[Gemini] reply was not JSON: {raw[:160]!r}")
        return default
    return value


_MISSING = object()


class GeminiLLMClient:
    """LLMClient implementation backed by core.gemini."""

    def generate_text(self, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> str | None:
        t = FAST if tier == "fast" else SMART
        return text(prompt, tier=t, timeout_ms=int(timeout_s * 1000))

    def generate_json(self, prompt: str, *, tier: str = "default", timeout_s: float = 30.0) -> dict | None:
        t = FAST if tier == "fast" else SMART
        res = as_json(prompt, tier=t, timeout_ms=int(timeout_s * 1000))
        return res if isinstance(res, dict) else None


class GeminiVisionService:
    """VisionService implementation backed by core.gemini."""

    def describe(self, image, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> str | None:
        from google.genai import types as gtypes

        part = gtypes.Part.from_bytes(data=image.data, mime_type=image.mime_type)
        t = FAST if tier == "fast" else SMART
        return text([part, prompt], tier=t, timeout_ms=int(timeout_s * 1000))

    def verify(self, image, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> str | None:
        return self.describe(image, prompt, tier=tier, timeout_s=timeout_s)


def get_llm_client():
    return GeminiLLMClient()


def get_vision_service():
    return GeminiVisionService()
