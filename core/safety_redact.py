"""Pre-cloud secret redaction guard (adapted from OpenUltron ultron_safety.py).

Scrubs API keys, tokens, private keys, Luhn-valid card numbers, OTPs, cookies,
Bearer/Authorization headers, URL query credentials, and known env/config secrets
before tool outputs reach Gemini or disk audit logs.
"""

from __future__ import annotations

import os
import re
from typing import Any

from memory.config_manager import get_user_data_dir

HIDDEN = "[hidden]"

_PATTERNS = [
    re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(-----END [A-Z ]*PRIVATE KEY-----|$)",
        re.S,
    ),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bnvapi-[A-Za-z0-9_-]{20,}"),
    re.compile(r"\brm-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"),
    re.compile(r"\bxox[abpr]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\b\d{8,10}:AA[A-Za-z0-9_-]{30,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]

_LABELLED = re.compile(
    r"(?i)\b(password|passcode|passwd|pwd|pin|cvv|cvc|secret|api[ _-]?key|access[ _-]?token|auth[ _-]?token)"
    r"(\s*(?:is|:|=|-)\s*)([^\s&]+)"
)
_OTP = re.compile(
    r"(?i)\b(otp|one[- ]time|verification|security|login|sign[- ]?in|auth\w*|confirmation)\b"
    r"([^.\n\d]{0,40}?)\b(\d{4,8})\b"
)
_CARD = re.compile(r"\b(?:\d[ -]?){12,18}\d\b")

_STRONG_PARTS = frozenset(
    {
        "PASSWORD",
        "PASSWD",
        "PASSPHRASE",
        "PASSCODE",
        "SECRET",
        "SECRETS",
        "TOKEN",
        "CREDENTIAL",
        "CREDENTIALS",
        "AUTHORIZATION",
        "BEARER",
        "ICS",
        "APIKEY",
    }
)
_KEY_QUALIFIERS = frozenset(
    {
        "API",
        "SECRET",
        "PRIVATE",
        "ACCESS",
        "CLIENT",
        "SIGNING",
        "ENCRYPTION",
        "MASTER",
        "AUTH",
        "ACCOUNT",
    }
)
_NAME_SPLIT = re.compile(r"[^A-Za-z0-9]+|(?<=[a-z])(?=[A-Z])")
_WIDE_WORDS = ("KEY", "TOKEN", "PASSWORD", "SECRET", "_ICS")

_JSON_SECRET = re.compile(
    r"(?i)(\"[A-Za-z0-9_.-]*(?:api[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|id[_-]?token|launch[_-]?token|session[_-]?id|sessionid|"
    r"session[_-]?token|secret|password|passwd|cookie|set-cookie|bearer|token|"
    r"authorization)\"\s*:\s*\")((?:\\.|[^\"\\]){4,})(\")"
)
_ENV_LINE = re.compile(r"^([ \t]*(?:export[ \t]+)?)([A-Za-z0-9_.-]+)([ \t]*=)(.*)$")
_COOKIE_HEADER = re.compile(r"(?im)^([ \t]*(?:set-)?cookie[ \t]*:[ \t]*).*$")
_COOKIE_PAIR = re.compile(
    r"(?i)\b(sessionid|session_id|sid|hsid|ssid|apisid|sapisid|__secure-[a-z0-9_-]+|"
    r"xs|s|nid|launch_token|connect\.sid|csrf_token|csrftoken|_gh_sess|"
    r"__requestverificationtoken)(\s*=\s*)([^;&\s\"']+)"
)
_COOKIE_TOKEN = re.compile(r"^[A-Za-z0-9._~+/=-]+$")
_BEARER = re.compile(r"(?i)\b(bearer[ \t]+)([A-Za-z0-9._~+/=-]{8,})")
_AUTH_HEADER = re.compile(r"(?im)^([ \t]*authorization[ \t]*:[ \t]*)(.+)$")
_QUERY_PARAM = re.compile(
    r"(?i)([?&](?:access_token|refresh_token|id_token|api_key|apikey|key|token|"
    r"password|passwd|secret|session|sessionid|auth|authorization|cookie)=)([^&#\s]+)"
)


def _luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        d = int(ch)
        if alt:
            d = d * 2 - 9 if d > 4 else d * 2
        total, alt = total + d, not alt
    return total % 10 == 0


def _name_parts(name: str) -> list[str]:
    return [p.upper() for p in _NAME_SPLIT.split(name or "") if p]


def _name_is_secret(name: str) -> bool:
    parts = _name_parts(name)
    if any(p in _STRONG_PARTS for p in parts):
        return True
    for i, part in enumerate(parts):
        if part == "KEY" and i and parts[i - 1] in _KEY_QUALIFIERS:
            return True
        if part in ("ID", "COOKIE", "SESSION") and i and parts[i - 1] == "SESSION":
            return True
    return False


def _name_names_a_secret(name: str) -> bool:
    upper = (name or "").upper()
    return any(word in upper for word in _WIDE_WORDS)


def _is_cookie_value(value: str) -> bool:
    if not _COOKIE_TOKEN.match(value):
        return False
    has_digit = any(ch.isdigit() for ch in value)
    has_alpha = any(ch.isalpha() for ch in value)
    return (has_digit and has_alpha) or len(value) >= 16


def _looks_like_credential(value: str) -> bool:
    if any(ch.isdigit() for ch in value):
        return True
    if value != value.lower() and value != value.upper():
        return True
    return len(value) >= 32


def _env_secrets() -> list[str]:
    return sorted(
        {v.strip() for k, v in os.environ.items() if _name_names_a_secret(k) and len(v.strip()) >= 8},
        key=len,
        reverse=True,
    )


_FILE_SECRETS_CACHE: dict[str, Any] = {"path": None, "stamp": None, "values": []}


def _file_secrets() -> list[str]:
    """Read known secret values from .env / cloud-keys.env if present (mtime-cached)."""
    try:
        candidates = [
            get_user_data_dir() / ".env",
            get_user_data_dir() / "cloud-keys.env",
        ]
        values: list[str] = []
        for path in candidates:
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if _FILE_SECRETS_CACHE["path"] == path and _FILE_SECRETS_CACHE["stamp"] == mtime:
                values.extend(_FILE_SECRETS_CACHE["values"])
                continue
            parsed: list[str] = []
            try:
                text = path.read_text(encoding="utf-8-sig")
            except OSError:
                text = ""
            for raw in text.splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                v = v.strip().strip("\"'")
                if _name_names_a_secret(k) and len(v) >= 8:
                    parsed.append(v)
            _FILE_SECRETS_CACHE.update(path=path, stamp=mtime, values=parsed)
            values.extend(parsed)
        return sorted(set(values), key=len, reverse=True)
    except Exception:
        return []


def _redact_lines(text: str) -> str:
    if "=" not in text:
        return text
    out: list[str] = []
    for line in text.split("\n"):
        m = _ENV_LINE.match(line)
        if m and _name_is_secret(m.group(2)):
            out.append(f"{m.group(1)}{m.group(2)}{m.group(3)}{HIDDEN}")
        else:
            out.append(line)
    return "\n".join(out)


def redact(text: str) -> str:
    """Scrub secrets, credentials, OTPs, cards, and env values from *text*."""
    if not text:
        return text
    for value in (*_env_secrets(), *_file_secrets()):
        if value:
            text = text.replace(value, HIDDEN)
    try:
        from memory.config_manager import redact_secret

        text = redact_secret(text)
    except Exception:
        pass
    for pat in _PATTERNS:
        text = pat.sub(HIDDEN, text)
    text = _JSON_SECRET.sub(lambda m: f"{m.group(1)}{HIDDEN}{m.group(3)}", text)
    text = _redact_lines(text)
    text = _COOKIE_HEADER.sub(lambda m: f"{m.group(1)}{HIDDEN}", text)
    text = _COOKIE_PAIR.sub(
        lambda m: (f"{m.group(1)}{m.group(2)}{HIDDEN}" if _is_cookie_value(m.group(3)) else m.group(0)),
        text,
    )
    text = _BEARER.sub(
        lambda m: (f"{m.group(1)}{HIDDEN}" if _looks_like_credential(m.group(2)) else m.group(0)),
        text,
    )
    text = _LABELLED.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", text)
    text = _OTP.sub(lambda m: f"{m.group(1)}{m.group(2)}{HIDDEN}", text)
    text = _AUTH_HEADER.sub(lambda m: f"{m.group(1)}{HIDDEN}", text)
    text = _QUERY_PARAM.sub(lambda m: f"{m.group(1)}{HIDDEN}", text)

    def _card(m: re.Match[str]) -> str:
        digits = re.sub(r"\D", "", m.group(0))
        return HIDDEN if 13 <= len(digits) <= 19 and _luhn(digits) else m.group(0)

    return _CARD.sub(_card, text)


def looks_secret(text: str) -> bool:
    return redact(text) != text


__all__ = ["HIDDEN", "looks_secret", "redact"]
