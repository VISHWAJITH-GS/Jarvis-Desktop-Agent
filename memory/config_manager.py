import json
import logging
import os
import platform
import re
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


def get_user_data_dir() -> Path:
    """Return the per-user runtime data directory outside the repository."""
    if platform.system() == "Windows":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "JARVIS"
    elif platform.system() == "Darwin":
        base = Path.home() / "Library" / "Application Support" / "JARVIS"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "jarvis"
    base.mkdir(parents=True, exist_ok=True)
    return base


BASE_DIR = get_base_dir()
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "api_keys.json"
_DEFAULT_CONFIG_FILE = CONFIG_FILE
_ENV_FILE = BASE_DIR / ".env"
CONFIG_TEMPLATE = CONFIG_DIR / "api_keys.template.json"

_KEYRING_SERVICE = "JARVIS_Mark_LVI"
_KEYRING_USER = "gemini_api_key"
_DOTENV_LOADED_MTIME_NS: Optional[int] = None
_DOTENV_CACHE: dict[str, str] = {}

_SECRET_PATTERNS = [
    re.compile(r"AIza[0-9A-Za-z-_]{35}"),  # Google API Key pattern
    re.compile(r"sk-[a-zA-Z0-9]{20,}"),  # Standard secret key prefix
]


def _is_keyring_available() -> bool:
    """Check if keyring package is available with an active backend."""
    try:
        import keyring
        import keyring.backends.fail

        b = keyring.get_keyring()
        if isinstance(b, keyring.backends.fail.Keyring):
            return False
        return True
    except Exception:
        return False


def _restrict_file_permissions(path: Path) -> None:
    """Restrict access permissions to the owner where the OS allows."""
    try:
        if not path.exists():
            return
        if platform.system() == "Windows":
            # Best effort ACL restriction on Windows
            try:
                user = os.getlogin()
                subprocess.run(
                    ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:(R,W)"],
                    capture_output=True,
                    timeout=5,
                )
            except Exception:
                os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
        else:
            os.chmod(path, 0o600)
    except Exception:
        pass


def redact_secret(text: str) -> str:
    """Redact sensitive API keys and secrets from logs and messages."""
    if not isinstance(text, str) or not text:
        return text
    redacted = text
    # 1. Redact known stored keys (single key, worker keys, and multi-key pool)
    try:
        keys_to_redact: list[str] = []
        single = get_gemini_key()
        if single:
            keys_to_redact.append(single)
        for k in get_gemini_keys():
            if k and k not in keys_to_redact:
                keys_to_redact.append(k)
        for key in keys_to_redact:
            if key and len(key) >= 8 and key in redacted:
                redacted = redacted.replace(key, "[REDACTED_API_KEY]")
    except Exception:
        pass
    # 2. Redact regex patterns
    for pat in _SECRET_PATTERNS:
        redacted = pat.sub("[REDACTED_SECRET]", redacted)
    return redacted


def scan_for_secrets(text: str) -> list[str]:
    """Return any suspicious secret strings identified in text."""
    if not isinstance(text, str) or not text:
        return []
    matches = []
    try:
        key = get_gemini_key()
        if key and len(key) >= 8 and key in text:
            matches.append("Configured Gemini API key detected in text")
    except Exception:
        pass
    for pat in _SECRET_PATTERNS:
        found = pat.findall(text)
        if found:
            matches.extend(found)
    return matches


def ensure_config_dir() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)


def ensure_config_exists() -> None:
    ensure_config_dir()
    if not CONFIG_FILE.exists() and CONFIG_TEMPLATE.exists():
        try:
            CONFIG_FILE.write_text(CONFIG_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8")
        except Exception:
            pass


TRUST_LEVEL_STRICT = "strict"
TRUST_LEVEL_BALANCED = "balanced"
TRUST_LEVEL_TRUSTED = "trusted"
VALID_TRUST_LEVELS = (TRUST_LEVEL_STRICT, TRUST_LEVEL_BALANCED, TRUST_LEVEL_TRUSTED)


def get_trust_level() -> str:
    """Return user trust level: 'strict', 'balanced' (default), or 'trusted'."""
    val = str(load_api_keys().get("trust_level", TRUST_LEVEL_BALANCED)).strip().lower()
    return val if val in VALID_TRUST_LEVELS else TRUST_LEVEL_BALANCED


def set_trust_level(level: str) -> None:
    """Persist user trust level setting."""
    clean = str(level).strip().lower()
    if clean not in VALID_TRUST_LEVELS:
        raise ValueError(f"Invalid trust level '{level}'. Must be one of {VALID_TRUST_LEVELS}")
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["trust_level"] = clean
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


DEFAULT_ALLOWED_SUBNETS = [
    "127.0.0.0/8",
    "::1/128",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
]


def get_dashboard_allow_lan() -> bool:
    """Return whether the dashboard is allowed to bind to LAN (default False: loopback only)."""
    return bool(load_api_keys().get("dashboard_allow_lan", False))


def set_dashboard_allow_lan(allow: bool) -> None:
    """Configure whether the dashboard binds to LAN or loopback only."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["dashboard_allow_lan"] = bool(allow)
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_dashboard_allowed_subnets() -> list[str]:
    """Return list of IP CIDR subnets allowed to access the dashboard."""
    subnets = load_api_keys().get("dashboard_allowed_subnets")
    if isinstance(subnets, list) and subnets:
        return [str(s).strip() for s in subnets if str(s).strip()]
    return list(DEFAULT_ALLOWED_SUBNETS)


def set_dashboard_allowed_subnets(subnets: list[str]) -> None:
    """Set allowed IP CIDR subnets for dashboard access."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["dashboard_allowed_subnets"] = [str(s).strip() for s in subnets if str(s).strip()]
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def _migrate_plaintext_key_to_keyring(data: dict) -> bool:
    """Migrate plaintext key from json dict to OS keyring if available."""
    if not _is_keyring_available():
        return False
    plaintext_key = str(data.get("gemini_api_key") or "").strip()
    if plaintext_key:
        try:
            import keyring

            keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, plaintext_key)
            del data["gemini_api_key"]
            CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
            print("[Config] 🔒 Auto-migrated Gemini API key to OS credential store.")
            return True
        except Exception as e:
            print(f"[Config] ⚠️ Keyring migration failed: {e}")
            return False
    return False


def save_api_keys(gemini_api_key: str) -> None:
    ensure_config_dir()
    clean_key = gemini_api_key.strip()

    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    if _is_keyring_available():
        try:
            import keyring

            keyring.set_password(_KEYRING_SERVICE, _KEYRING_USER, clean_key)
            # Remove secret key from JSON file so it is never stored plaintext
            data.pop("gemini_api_key", None)
            CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
            return
        except Exception as e:
            print(f"[Config] ⚠️ OS Keyring error ({e}) — falling back to restricted file storage.")

    # Fallback path when keyring is unavailable
    print("[Config] ⚠️ OS Keyring unavailable — saving API key to config/api_keys.json with restricted permissions.")
    data["gemini_api_key"] = clean_key
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")
    _restrict_file_permissions(CONFIG_FILE)


_CONFIG_CACHE_LOCK = __import__("threading").Lock()
_CONFIG_CACHE_PATH: Optional[Path] = None
_CONFIG_CACHE_MTIME_NS: Optional[int] = None
_CONFIG_CACHE_DATA: Optional[dict] = None


def load_api_keys() -> dict:
    global _CONFIG_CACHE_PATH, _CONFIG_CACHE_MTIME_NS, _CONFIG_CACHE_DATA
    if not CONFIG_FILE.exists():
        with _CONFIG_CACHE_LOCK:
            _CONFIG_CACHE_PATH = CONFIG_FILE
            _CONFIG_CACHE_MTIME_NS = None
            _CONFIG_CACHE_DATA = None
        return {}
    try:
        mtime_ns = CONFIG_FILE.stat().st_mtime_ns
        with _CONFIG_CACHE_LOCK:
            if (
                _CONFIG_CACHE_PATH == CONFIG_FILE
                and _CONFIG_CACHE_MTIME_NS == mtime_ns
                and _CONFIG_CACHE_DATA is not None
            ):
                return dict(_CONFIG_CACHE_DATA)

        data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        # Auto-migrate plaintext key if keyring is active
        if "gemini_api_key" in data and _is_keyring_available():
            _migrate_plaintext_key_to_keyring(data)
            try:
                mtime_ns = CONFIG_FILE.stat().st_mtime_ns
            except OSError:
                pass
        with _CONFIG_CACHE_LOCK:
            _CONFIG_CACHE_PATH = CONFIG_FILE
            _CONFIG_CACHE_MTIME_NS = mtime_ns
            _CONFIG_CACHE_DATA = dict(data) if isinstance(data, dict) else {}
        return data
    except Exception as e:
        print(f"❌ Failed to load api_keys.json: {e}")
        return {}


def _get_dotenv_var(name: str) -> Optional[str]:
    """Read a variable from .env without mutating os.environ (default runtime config only)."""
    global _DOTENV_LOADED_MTIME_NS, _DOTENV_CACHE
    if CONFIG_FILE != _DEFAULT_CONFIG_FILE or not _ENV_FILE.exists():
        return None
    try:
        mtime_ns = _ENV_FILE.stat().st_mtime_ns
        if _DOTENV_LOADED_MTIME_NS != mtime_ns:
            parsed: dict[str, str] = {}
            for raw_line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                v = v.strip().strip('"').strip("'")
                if not k or not v:
                    continue
                low = v.lower()
                if v in _PLACEHOLDER_KEYS or low.startswith("your_gemini_") or low == "your_api_key_here":
                    continue
                parsed[k] = v
            _DOTENV_CACHE = parsed
            _DOTENV_LOADED_MTIME_NS = mtime_ns
        return _DOTENV_CACHE.get(name)
    except Exception:
        return None


def get_gemini_key() -> str | None:
    # 1. Environment variable override
    env_key = os.environ.get("GEMINI_API_KEY")
    if env_key and len(env_key.strip()) > 8:
        return env_key.strip()

    # 2. OS Keyring (Windows Credential Manager / Keychain / SecretService)
    if _is_keyring_available():
        try:
            import keyring

            stored = keyring.get_password(_KEYRING_SERVICE, _KEYRING_USER)
            if stored and len(stored.strip()) > 8:
                return stored.strip()
        except Exception:
            pass

    # 3. Fallback: check config/api_keys.json (and auto-migrate if possible)
    raw_data = {}
    if CONFIG_FILE.exists():
        try:
            raw_data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass

    file_key = str(raw_data.get("gemini_api_key") or "").strip()
    if file_key:
        if _is_keyring_available():
            _migrate_plaintext_key_to_keyring(raw_data)
        return file_key

    # 4. Default runtime .env & legacy keyring fallbacks
    dotenv_key = _get_dotenv_var("GEMINI_API_KEY")
    if dotenv_key and len(dotenv_key) > 8:
        return dotenv_key

    if CONFIG_FILE == _DEFAULT_CONFIG_FILE and _is_keyring_available():
        try:
            import keyring

            legacy = keyring.get_password("jarvis", "gemini")
            if legacy and len(legacy.strip()) > 8:
                return legacy.strip()
        except Exception:
            pass

    return None


def get_gemini_worker_key_1() -> str | None:
    """Return GEMINI_WORKER_KEY_1 with clean fallback to main GEMINI_API_KEY."""
    env_key = os.environ.get("GEMINI_WORKER_KEY_1")
    if env_key and len(env_key.strip()) > 8:
        return env_key.strip()

    if CONFIG_FILE.exists():
        try:
            raw_data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            file_key = str(raw_data.get("gemini_worker_key_1") or "").strip()
            if file_key and len(file_key) > 8:
                return file_key
        except Exception:
            pass

    dotenv_key = _get_dotenv_var("GEMINI_WORKER_KEY_1")
    if dotenv_key and len(dotenv_key) > 8:
        return dotenv_key

    return get_gemini_key()


def get_gemini_worker_key_2() -> str | None:
    """Return GEMINI_WORKER_KEY_2 with clean fallback to main GEMINI_API_KEY."""
    env_key = os.environ.get("GEMINI_WORKER_KEY_2")
    if env_key and len(env_key.strip()) > 8:
        return env_key.strip()

    if CONFIG_FILE.exists():
        try:
            raw_data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
            file_key = str(raw_data.get("gemini_worker_key_2") or "").strip()
            if file_key and len(file_key) > 8:
                return file_key
        except Exception:
            pass

    dotenv_key = _get_dotenv_var("GEMINI_WORKER_KEY_2")
    if dotenv_key and len(dotenv_key) > 8:
        return dotenv_key

    return get_gemini_key()


def get_gemini_key_pool() -> dict[str, str | None]:
    """Return isolated key pool mapping: main, worker_1, worker_2."""
    return {
        "main": get_gemini_key(),
        "worker_1": get_gemini_worker_key_1(),
        "worker_2": get_gemini_worker_key_2(),
    }


_PLACEHOLDER_KEYS = frozenset({
    "YOUR_GEMINI_API_KEY_HERE",
    "YOUR_GEMINI_API_KEY_1_HERE",
    "YOUR_GEMINI_API_KEY_2_HERE",
    "YOUR_GEMINI_API_KEY_3_HERE",
    "YOUR_API_KEY_HERE",
})


def get_gemini_keys() -> list[str]:
    """Return ordered, deduplicated list of configured Gemini API keys.

    Reads ``gemini_api_keys`` (list) from config/api_keys.json when present and
    non-empty; otherwise falls back to legacy ``gemini_api_key``,
    ``gemini_worker_key_1``, and ``gemini_worker_key_2`` (and env/keyring).
    """
    keys: list[str] = []

    def _add(val: Any) -> None:
        if not isinstance(val, str):
            return
        cleaned = val.strip()
        if not cleaned or cleaned in _PLACEHOLDER_KEYS:
            return
        if cleaned not in keys:
            keys.append(cleaned)

    env_multi = os.environ.get("GEMINI_API_KEYS", "") or (_get_dotenv_var("GEMINI_API_KEYS") or "")
    if env_multi.strip():
        for part in env_multi.split(","):
            _add(part)
        if keys:
            return keys

    raw_data: dict = {}
    if CONFIG_FILE.exists():
        try:
            raw_data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            raw_data = {}

    multi = raw_data.get("gemini_api_keys")
    if isinstance(multi, list):
        for item in multi:
            _add(item)
    if keys:
        return keys

    # Legacy fallback: main + worker_1 + worker_2
    _add(get_gemini_key())
    _add(get_gemini_worker_key_1())
    _add(get_gemini_worker_key_2())
    return keys


def is_configured() -> bool:
    key = get_gemini_key()
    return bool(key and len(key) > 15)


def get_assistant_name() -> str:
    """Return the configured assistant name, or 'JARVIS' if not set."""
    return load_api_keys().get("assistant_name", "JARVIS") or "JARVIS"


def get_user_name() -> str:
    """Return the configured user name for addressing."""
    return load_api_keys().get("user_name", "")


def save_assistant_config(assistant_name: str, user_name: str) -> None:
    """Persist assistant name and user name to config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["assistant_name"] = assistant_name.strip() or "JARVIS"
    data["user_name"] = user_name.strip()
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Assistant voice ──────────────────────────────────────────────────────────
# Gemini Live prebuilt voices. Names are proper nouns — identical in every
# language, so this list is safe to show verbatim in any locale.
AVAILABLE_VOICES = ["Charon", "Puck", "Kore", "Fenrir", "Aoede"]
DEFAULT_VOICE = "Charon"


def get_voice() -> str:
    """Return the configured Live voice, falling back to the default if unset
    or if the stored value is not a voice we recognise."""
    v = load_api_keys().get("voice_name", DEFAULT_VOICE) or DEFAULT_VOICE
    return v if v in AVAILABLE_VOICES else DEFAULT_VOICE


def save_voice(voice_name: str) -> None:
    """Persist the chosen Live voice. Unknown names collapse to the default so a
    bad value can never reach the API and break the session."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    v = (voice_name or "").strip()
    data["voice_name"] = v if v in AVAILABLE_VOICES else DEFAULT_VOICE
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


DEFAULT_WAKE_WORDS = ["Jarvis"]
DEFAULT_WAKE_WORD_THRESHOLD = 0.200
DEFAULT_WAKE_SIMILARITY_THRESHOLD = 0.55
DEFAULT_IDLE_SLEEP_TIMEOUT = 180.0  # 3 minutes
DEFAULT_AUTO_SLEEP_ENABLED = False
DEFAULT_WAKE_WORD_ENABLED = True


def get_auto_sleep_enabled() -> bool:
    """Whether JARVIS automatically transitions to low-power SLEEPING mode when idle."""
    val = load_api_keys().get("auto_sleep_enabled")
    if val is not None:
        return bool(val)
    raw_timeout = load_api_keys().get("idle_sleep_timeout")
    if raw_timeout is not None:
        try:
            if float(raw_timeout) <= 0:
                return False
        except (TypeError, ValueError):
            pass
    return DEFAULT_AUTO_SLEEP_ENABLED


def save_auto_sleep_enabled(enabled: bool) -> None:
    _save_flag("auto_sleep_enabled", bool(enabled))


def get_wake_word_enabled() -> bool:
    """Whether local wake-word gating starts asleep on boot (auto-sleep still wakes on wake word)."""
    val = load_api_keys().get("wake_word_enabled")
    if val is not None:
        return bool(val)
    return DEFAULT_WAKE_WORD_ENABLED


def get_wake_word_whisper_spotter() -> bool:
    """Config flag to enable secondary faster-whisper keyword spotter (default False to conserve ~50-100MB RAM)."""
    return bool(load_api_keys().get("enable_whisper_spotter", False))


def save_wake_word_whisper_spotter(enabled: bool) -> None:
    _save_flag("enable_whisper_spotter", bool(enabled))


def save_wake_word_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["wake_word_enabled"] = bool(enabled)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_wake_words() -> list[str]:
    """Active wake words used to wake JARVIS from sleep. Default: ['Jarvis']."""
    v = load_api_keys().get("wake_words")
    if isinstance(v, list):
        cleaned = [str(w).strip() for w in v if str(w).strip() and str(w).strip().lower() != "hello"]
        if cleaned:
            return cleaned
    return list(DEFAULT_WAKE_WORDS)


def save_wake_words(words: list[str]) -> None:
    cleaned = [str(w).strip() for w in (words or []) if str(w).strip() and str(w).strip().lower() != "hello"]
    _save_flag("wake_words", cleaned or list(DEFAULT_WAKE_WORDS))


def get_wake_word_threshold() -> float:
    """Wake-word sensitivity threshold in [0.0, 1.0]. Default: 0.200."""
    raw = load_api_keys().get("wake_word_threshold", DEFAULT_WAKE_WORD_THRESHOLD)
    try:
        t = float(raw)
        if t > 1.0 and t <= 1000.0:
            t = t / 1000.0
        return max(0.0, min(1.0, t))
    except (TypeError, ValueError):
        return DEFAULT_WAKE_WORD_THRESHOLD


def save_wake_word_threshold(threshold: float) -> None:
    try:
        t = float(threshold)
        if t > 1.0 and t <= 1000.0:
            t = t / 1000.0
        val = max(0.0, min(1.0, t))
    except (TypeError, ValueError):
        val = DEFAULT_WAKE_WORD_THRESHOLD
    _save_flag("wake_word_threshold", round(val, 4))


def get_wake_similarity_threshold() -> float:
    """Fuzzy similarity threshold in [0.50, 1.0] for matching spoken 'Jarvis' variants."""
    raw = load_api_keys().get("wake_similarity_threshold", DEFAULT_WAKE_SIMILARITY_THRESHOLD)
    try:
        t = float(raw)
        if t > 1.0 and t <= 100.0:
            t = t / 100.0
        return max(0.50, min(1.0, t))
    except (TypeError, ValueError):
        return DEFAULT_WAKE_SIMILARITY_THRESHOLD


def save_wake_similarity_threshold(threshold: float) -> None:
    try:
        t = float(threshold)
        if t > 1.0 and t <= 100.0:
            t = t / 100.0
        val = max(0.50, min(1.0, t))
    except (TypeError, ValueError):
        val = DEFAULT_WAKE_SIMILARITY_THRESHOLD
    _save_flag("wake_similarity_threshold", round(val, 4))


def get_idle_sleep_timeout() -> float:
    """Seconds of complete inactivity before auto-sleeping. Default: 180.0 (3 minutes).
    Returns 0.0 if auto-sleep is disabled."""
    if not get_auto_sleep_enabled():
        return 0.0
    raw = load_api_keys().get("idle_sleep_timeout", DEFAULT_IDLE_SLEEP_TIMEOUT)
    try:
        val = float(raw)
        if val <= 0:
            return 0.0
        return val if val >= 5.0 else DEFAULT_IDLE_SLEEP_TIMEOUT
    except (TypeError, ValueError):
        return DEFAULT_IDLE_SLEEP_TIMEOUT


def save_idle_sleep_timeout(seconds: float) -> None:
    try:
        val = float(seconds)
        if val <= 0:
            save_auto_sleep_enabled(False)
            _save_flag("idle_sleep_timeout", 0.0)
            return
        val = max(5.0, val)
        save_auto_sleep_enabled(True)
    except (TypeError, ValueError):
        val = DEFAULT_IDLE_SLEEP_TIMEOUT
    _save_flag("idle_sleep_timeout", val)


def get_push_to_talk_enabled() -> bool:
    """Hold-a-key-to-speak. When on, the mic is closed unless the chord is held."""
    return load_api_keys().get("push_to_talk_enabled", False)


def save_push_to_talk_enabled(enabled: bool) -> None:
    _save_flag("push_to_talk_enabled", enabled)


DEFAULT_MUTE_SHORTCUT = ["ctrl", "alt", "j"]
DEFAULT_FORCE_LISTENING_SHORTCUT = ["ctrl", "alt", "k"]


def get_listening_shortcut() -> list[str]:
    """Global keyboard shortcut for Toggle Mute / Sleep. Default Ctrl+Alt+J."""
    cfg = load_api_keys()
    v = cfg.get("global_mute_shortcut") or cfg.get("global_listening_shortcut")
    if isinstance(v, list) and v:
        cleaned = [str(k).lower() for k in v]
        # Auto-heal legacy inversion where mute was mapped to k or s
        if cleaned in (["ctrl", "alt", "k"], ["ctrl", "alt", "s"]):
            return list(DEFAULT_MUTE_SHORTCUT)
        return cleaned
    return list(DEFAULT_MUTE_SHORTCUT)


def get_mute_shortcut() -> list[str]:
    """Canonical alias for get_listening_shortcut (Ctrl+Alt+J)."""
    return get_listening_shortcut()


def save_listening_shortcut(chord: list[str]) -> None:
    cleaned = [str(k).lower() for k in chord]
    _save_flag("global_listening_shortcut", cleaned)
    _save_flag("global_mute_shortcut", cleaned)


def save_mute_shortcut(chord: list[str]) -> None:
    save_listening_shortcut(chord)


def get_force_listening_shortcut() -> list[str]:
    """Global keyboard shortcut for Force Listening from any state. Default Ctrl+Alt+K."""
    cfg = load_api_keys()
    v = cfg.get("global_force_listening_shortcut") or cfg.get("global_emergency_stop_shortcut")
    if isinstance(v, list) and v:
        cleaned = [str(k).lower() for k in v]
        # Auto-heal legacy inversion where force listening was mapped to s or j
        if cleaned in (["ctrl", "alt", "s"], ["ctrl", "alt", "j"]):
            return list(DEFAULT_FORCE_LISTENING_SHORTCUT)
        return cleaned
    return list(DEFAULT_FORCE_LISTENING_SHORTCUT)


def save_force_listening_shortcut(chord: list[str]) -> None:
    cleaned = [str(k).lower() for k in chord]
    _save_flag("global_force_listening_shortcut", cleaned)
    _save_flag("global_emergency_stop_shortcut", cleaned)


def get_emergency_stop_shortcut() -> list[str]:
    """Legacy alias for the Ctrl+Alt+K global shortcut."""
    return get_force_listening_shortcut()


def save_emergency_stop_shortcut(chord: list[str]) -> None:
    save_force_listening_shortcut(chord)


def sanitize_hotkeys_and_wake_words() -> None:
    """Ensure config/api_keys.json contains proper shortcuts and wake words."""
    try:
        cfg = load_api_keys()
        dirty = False
        if cfg.get("wake_words") != ["Jarvis"]:
            save_wake_words(["Jarvis"])
            dirty = True
        if cfg.get("wake_word_enabled") is None:
            save_wake_word_enabled(DEFAULT_WAKE_WORD_ENABLED)
            dirty = True
        if cfg.get("global_listening_shortcut") != ["ctrl", "alt", "j"]:
            save_listening_shortcut(["ctrl", "alt", "j"])
            dirty = True
        if cfg.get("global_mute_shortcut") != ["ctrl", "alt", "j"]:
            _save_flag("global_mute_shortcut", ["ctrl", "alt", "j"])
            dirty = True
        if cfg.get("global_force_listening_shortcut") != ["ctrl", "alt", "k"]:
            save_force_listening_shortcut(["ctrl", "alt", "k"])
            dirty = True
        if cfg.get("global_emergency_stop_shortcut") != ["ctrl", "alt", "k"]:
            _save_flag("global_emergency_stop_shortcut", ["ctrl", "alt", "k"])
            dirty = True
        try:
            raw_th = cfg.get("wake_word_threshold")
            if raw_th is None:
                save_wake_word_threshold(DEFAULT_WAKE_WORD_THRESHOLD)
                dirty = True
            else:
                curr_th = float(raw_th)
                if curr_th <= 0.0 or curr_th > 1.0:
                    save_wake_word_threshold(DEFAULT_WAKE_WORD_THRESHOLD)
                    dirty = True
        except (TypeError, ValueError):
            save_wake_word_threshold(DEFAULT_WAKE_WORD_THRESHOLD)
            dirty = True
        if dirty:
            logger.info(
                "[Config] Sanitized hotkeys and wake word ('Jarvis' alone, Ctrl+Alt+J mute/sleep, Ctrl+Alt+K force listening)"
            )
    except Exception as e:
        logger.debug("[Config] Error sanitizing hotkeys and wake words: %s", e)


def get_mouse_gesture_enabled() -> bool:
    """Simultaneous Left+Right mouse button gesture to toggle listening."""
    return load_api_keys().get("global_mouse_gesture_enabled", True)


def save_mouse_gesture_enabled(enabled: bool) -> None:
    _save_flag("global_mouse_gesture_enabled", bool(enabled))


HUD_STYLES = ("face", "core")


def get_hud_style() -> str:
    """Which centrepiece the HUD draws: the animated head, or the reactor core.

    Taste, not capability — both render in the same software painter and cost
    about the same. Defaults to the head because that is what MARK LIV shipped
    with; anyone who preferred the older look can switch back in ⚙ and the
    choice survives a restart.
    """
    v = str(load_api_keys().get("hud_style", "face")).strip().lower()
    return v if v in HUD_STYLES else "face"


def save_hud_style(style: str) -> None:
    s = str(style or "").strip().lower()
    _save_flag("hud_style", s if s in HUD_STYLES else "face")


MINI_STYLES = ("orb", "notch")
DEFAULT_MINI_STYLE = "notch"


def get_mini_style() -> str:
    """Which minimized appearance JARVIS uses: 'notch' (default) or 'orb'.

    Uses the mtime-cached config loader so edits take effect immediately
    without restarting JARVIS.
    """
    v = str(load_api_keys().get("mini_style", DEFAULT_MINI_STYLE)).strip().lower()
    if v == "orb":
        return "orb"
    return "notch"


def save_mini_style(style: str) -> str:
    s = str(style or "").strip().lower()
    norm = "orb" if s == "orb" else "notch"
    _save_flag("mini_style", norm)
    return norm


def get_ui_scale() -> float:
    """How much larger than designed the whole interface is drawn, or 0 for
    'work it out from the screen'.

    Read once, before the window exists — Qt only takes a scale factor at
    start-up, so a change here applies on the next launch."""
    try:
        v = float(load_api_keys().get("ui_scale", 0) or 0)
    except (TypeError, ValueError):
        return 0.0
    return min(v, 3.0) if v >= 0.5 else 0.0


def save_ui_scale(scale: float) -> None:
    _save_flag("ui_scale", float(scale or 0))


# ── Live-session tuning ──────────────────────────────────────────────────────
# Everything here is optional and has a working default, so an untouched
# config behaves exactly like a configured one. Each value is also a way out:
# if a future model dislikes one of these, set it back and nothing else changes.


def get_thinking_enabled() -> bool:
    """Whether the Live model may spend tokens thinking before it answers.

    Off by default. A voice assistant is judged on how fast it starts talking,
    and the reasoning that actually needs deliberation in this app is delegated
    to the planning tools, which run on a separate non-Live model.
    """
    return bool(load_api_keys().get("thinking_enabled", False))


def save_thinking_enabled(enabled: bool) -> None:
    _save_flag("thinking_enabled", enabled)


def get_turn_tuning() -> dict:
    """How eagerly the server decides you have stopped speaking.

    OFF by default, and that default was earned. Cutting turns shorter looks
    like a free speed win and is not: proactive audio has to judge whether an
    utterance was even addressed to the assistant, and a turn clipped early
    gives it less to judge, so it stays quiet — and the reply to your first
    sentence only arrives once your second one has given it enough context.
    That reads as the assistant being a turn behind, which is far worse than
    the fraction of a second the tuning saves.

    Turn it on with "turn_tuning": {"enabled": true} if your own microphone and
    speaking pace suit it. `silence_ms` is the one that is felt: the pause the
    server sits through before accepting your turn is over.
    """
    cfg = load_api_keys().get("turn_tuning")
    cfg = cfg if isinstance(cfg, dict) else {}

    def _int(key, default, lo, hi):
        try:
            return max(lo, min(hi, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default

    return {
        "enabled": bool(cfg.get("enabled", False)),
        "silence_ms": _int("silence_ms", 550, 200, 3000),
        "prefix_ms": _int("prefix_ms", 150, 0, 1000),
        # "high" = quicker to decide speech has ended.
        "end_sensitivity": str(cfg.get("end_sensitivity", "high")).lower(),
        "start_sensitivity": str(cfg.get("start_sensitivity", "default")).lower(),
    }


def save_turn_tuning(values: dict) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    cur = data.get("turn_tuning")
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    data["turn_tuning"] = cur
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_proactive_audio_enabled() -> bool:
    """Whether the model gets to decide an utterance was not aimed at it and
    stay quiet.

    On by default — it is what stops the assistant answering the room. But it
    is also the first thing to switch off if replies ever seem to arrive a turn
    late: what looks like lag is usually the model having judged your previous
    sentence as not addressed to it, and only changing its mind once the next
    one arrives.
    """
    return bool(load_api_keys().get("proactive_audio", True))


def save_proactive_audio_enabled(enabled: bool) -> None:
    _save_flag("proactive_audio", enabled)


MEDIA_RESOLUTIONS = ("default", "low", "medium", "high")


def get_media_resolution() -> str:
    """How finely the model tokenises the screenshots and camera frames it is
    sent. 'medium' keeps on-screen text readable at a fraction of the tokens a
    full-resolution frame costs; 'low' is cheaper still but starts losing small
    text, which is most of what screen captures are for."""
    v = str(load_api_keys().get("media_resolution", "medium")).strip().lower()
    return v if v in MEDIA_RESOLUTIONS else "medium"


def save_media_resolution(value: str) -> None:
    v = str(value or "").strip().lower()
    _save_flag("media_resolution", v if v in MEDIA_RESOLUTIONS else "medium")


def _save_flag(key: str, value) -> None:
    """Read-modify-write one key without disturbing the rest of the config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data[key] = bool(value) if isinstance(value, bool) else value
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_phase0_turn_timers_enabled() -> bool:
    return bool(load_api_keys().get("phase0_turn_timers_enabled", True))


def save_phase0_turn_timers_enabled(enabled: bool) -> None:
    _save_flag("phase0_turn_timers_enabled", bool(enabled))


def get_phase1_event_bus_enabled() -> bool:
    return bool(load_api_keys().get("phase1_event_bus_enabled", True))


def save_phase1_event_bus_enabled(enabled: bool) -> None:
    _save_flag("phase1_event_bus_enabled", bool(enabled))


def get_phase2_fast_path_enabled() -> bool:
    return bool(load_api_keys().get("phase2_fast_path_enabled", True))


def save_phase2_fast_path_enabled(enabled: bool) -> None:
    _save_flag("phase2_fast_path_enabled", bool(enabled))


def get_phase3_local_llm_router_enabled() -> bool:
    return bool(load_api_keys().get("phase3_local_llm_router_enabled", True))


def save_phase3_local_llm_router_enabled(enabled: bool) -> None:
    _save_flag("phase3_local_llm_router_enabled", bool(enabled))


def get_phase4_fts5_memory_enabled() -> bool:
    return bool(load_api_keys().get("phase4_fts5_memory_enabled", True))


def save_phase4_fts5_memory_enabled(enabled: bool) -> None:
    _save_flag("phase4_fts5_memory_enabled", bool(enabled))


def get_phase5_isolation_drain_enabled() -> bool:
    return bool(load_api_keys().get("phase5_isolation_drain_enabled", True))


def save_phase5_isolation_drain_enabled(enabled: bool) -> None:
    _save_flag("phase5_isolation_drain_enabled", bool(enabled))


def get_phase6_modular_split_enabled() -> bool:
    return bool(load_api_keys().get("phase6_modular_split_enabled", True))


def save_phase6_modular_split_enabled(enabled: bool) -> None:
    _save_flag("phase6_modular_split_enabled", bool(enabled))


def get_phase7_trace_learning_enabled() -> bool:
    return bool(load_api_keys().get("phase7_trace_learning_enabled", True))


def save_phase7_trace_learning_enabled(enabled: bool) -> None:
    _save_flag("phase7_trace_learning_enabled", bool(enabled))


def get_small_agents_enabled() -> bool:
    return bool(load_api_keys().get("small_agents_enabled", True))


def save_small_agents_enabled(enabled: bool) -> None:
    _save_flag("small_agents_enabled", bool(enabled))


def get_brief_enabled() -> bool:
    return load_api_keys().get("morning_brief_enabled", True)


def save_brief_enabled(enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["morning_brief_enabled"] = enabled
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Audio devices ────────────────────────────────────────────────────────────
# Stored as device NAMES, not sounddevice indices. Indices shift every time a
# USB device is plugged in or removed, so a saved index silently starts pointing
# at a different microphone. The empty string means "system default", which is
# both the factory setting and what an unresolvable saved device falls back to —
# so unplugging a headset degrades to the built-in speakers instead of crashing.


def _patch_config(**fields) -> None:
    """Read-modify-write one or more keys in api_keys.json.

    Every setter in this file open-coded this. Collapsing it here means a new
    setting is one line, and there is one place where a corrupt config file is
    handled instead of nine."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data.update(fields)
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def get_input_device() -> str:
    """Microphone device name, or '' for the system default."""
    return (load_api_keys().get("conversation_microphone", "") or load_api_keys().get("input_device", "") or "").strip()


def save_input_device(name: str) -> None:
    _patch_config(input_device=(name or "").strip(), conversation_microphone=(name or "").strip())


def set_input_device(name: str) -> None:
    """Alias for save_input_device."""
    save_input_device(name)


def get_conversation_microphone() -> str:
    """Microphone used for speech conversation with JARVIS."""
    return get_input_device()


def save_conversation_microphone(name: str) -> None:
    """Save microphone used for speech conversation."""
    save_input_device(name)


def get_wake_microphone() -> str:
    """Microphone device name used for wake word detection, or '' for auto/default."""
    keys = load_api_keys()
    return (keys.get("wake_microphone", "") or keys.get("builtin_microphone", "") or "").strip()


def save_wake_microphone(name: str) -> None:
    """Save microphone device name used for wake word detection."""
    clean = (name or "").strip()
    _patch_config(wake_microphone=clean, builtin_microphone=clean)


def get_clock_style() -> str:
    """HUD center clock style: 'digital' or 'analog' (default: 'digital')."""
    val = str(load_api_keys().get("clock_style", "digital") or "digital").strip().lower()
    return "analog" if val == "analog" else "digital"


def save_clock_style(style: str) -> None:
    """Save HUD center clock style ('digital' or 'analog')."""
    norm = "analog" if str(style or "").strip().lower() == "analog" else "digital"
    _patch_config(clock_style=norm)


def get_output_device() -> str:
    """Speaker device name, or '' for the system default."""
    return (load_api_keys().get("output_device", "") or "").strip()


def save_output_device(name: str) -> None:
    _patch_config(output_device=(name or "").strip())


def set_output_device(name: str) -> None:
    """Alias for save_output_device."""
    save_output_device(name)


def get_bt_mic_policy() -> str:
    """Bluetooth mic routing policy: 'auto' (default), 'always_builtin', or 'follow_selection'."""
    keys = load_api_keys()
    audio_sec = keys.get("audio", {})
    val = ""
    if isinstance(audio_sec, dict) and "bt_mic_policy" in audio_sec:
        val = str(audio_sec.get("bt_mic_policy") or "")
    else:
        val = str(keys.get("bt_mic_policy") or "")
    norm = val.strip().lower()
    if norm in ("auto", "always_builtin", "follow_selection"):
        return norm
    return "auto"


def save_bt_mic_policy(policy: str) -> None:
    """Save Bluetooth mic routing policy ('auto', 'always_builtin', or 'follow_selection')."""
    norm = str(policy or "").strip().lower()
    if norm not in ("auto", "always_builtin", "follow_selection"):
        norm = "auto"
    keys = load_api_keys()
    audio_sec = dict(keys.get("audio", {})) if isinstance(keys.get("audio"), dict) else {}
    audio_sec["bt_mic_policy"] = norm
    _patch_config(audio=audio_sec, bt_mic_policy=norm)


def get_input_device_explicit() -> bool:
    """Whether the user explicitly picked a Bluetooth input device in the UI."""
    keys = load_api_keys()
    audio_sec = keys.get("audio", {})
    if isinstance(audio_sec, dict) and "input_device_explicit" in audio_sec:
        return bool(audio_sec.get("input_device_explicit"))
    return bool(keys.get("input_device_explicit", False))


def save_input_device_explicit(explicit: bool) -> None:
    """Persist whether the user explicitly picked a Bluetooth input device."""
    flag = bool(explicit)
    keys = load_api_keys()
    audio_sec = dict(keys.get("audio", {})) if isinstance(keys.get("audio"), dict) else {}
    audio_sec["input_device_explicit"] = flag
    _patch_config(audio=audio_sec, input_device_explicit=flag)


def set_voice_name(voice_name: str) -> None:
    """Alias for save_voice."""
    save_voice(voice_name)


# ── Audio Input Routing & Bluetooth Mode Settings ──────────────────────────

ROUTING_MODE_AUTO_HYBRID = "auto_hybrid"
ROUTING_MODE_BUILTIN_ONLY = "built_in_only"
ROUTING_MODE_BLUETOOTH_ONLY = "bluetooth_only"
DEFAULT_ROUTING_MODE = ROUTING_MODE_AUTO_HYBRID


def get_audio_routing_mode() -> str:
    """
    Hybrid Bluetooth audio routing mode:
      • 'auto_hybrid': Laptop mic for wake word in sleep (preserves A2DP stereo music);
                       switches to OPPO Bluetooth mic during conversation.
      • 'built_in_only': Always use Laptop built-in mic (music always stays stereo).
      • 'bluetooth_only': Always use OPPO Bluetooth mic (holds HFP call mode).
    Default: 'auto_hybrid'.
    """
    val = str(load_api_keys().get("audio_routing_mode", DEFAULT_ROUTING_MODE) or DEFAULT_ROUTING_MODE).strip().lower()
    if val in (ROUTING_MODE_AUTO_HYBRID, ROUTING_MODE_BUILTIN_ONLY, ROUTING_MODE_BLUETOOTH_ONLY):
        return val
    # Backward compatibility with older audio_input_mode / allow_bluetooth_mic flags
    if load_api_keys().get("allow_bluetooth_mic", False):
        return ROUTING_MODE_BLUETOOTH_ONLY
    if load_api_keys().get("audio_input_mode") == "manual":
        return ROUTING_MODE_BUILTIN_ONLY
    return DEFAULT_ROUTING_MODE


def save_audio_routing_mode(mode: str) -> None:
    norm = str(mode or "").strip().lower()
    if norm not in (ROUTING_MODE_AUTO_HYBRID, ROUTING_MODE_BUILTIN_ONLY, ROUTING_MODE_BLUETOOTH_ONLY):
        norm = DEFAULT_ROUTING_MODE
    _patch_config(audio_routing_mode=norm)


def get_builtin_microphone() -> str:
    """User-configured laptop built-in microphone name (e.g. 'Microphone Array (Realtek(R) Audio)'), or '' for auto."""
    return (load_api_keys().get("builtin_microphone", "") or "").strip()


def save_builtin_microphone(name: str) -> None:
    _patch_config(builtin_microphone=(name or "").strip())


def get_bluetooth_microphone() -> str:
    """User-configured Bluetooth microphone name (e.g. 'Headset (OPPO Enco Buds2)'), or '' for auto."""
    return (load_api_keys().get("bluetooth_microphone", "") or "").strip()


def save_bluetooth_microphone(name: str) -> None:
    _patch_config(bluetooth_microphone=(name or "").strip())


def get_audio_input_mode() -> str:
    """Input selection mode: 'auto' (avoid Bluetooth mic if BT output is active) or 'manual'."""
    val = str(load_api_keys().get("audio_input_mode", "auto") or "auto").strip().lower()
    return "manual" if val == "manual" else "auto"


def save_audio_input_mode(mode: str) -> None:
    norm = "manual" if str(mode or "").strip().lower() == "manual" else "auto"
    _patch_config(audio_input_mode=norm)


def get_allow_bluetooth_mic() -> bool:
    """Whether user explicitly permits Bluetooth HFP microphone usage."""
    return bool(load_api_keys().get("allow_bluetooth_mic", False))


def save_allow_bluetooth_mic(allowed: bool) -> None:
    _save_flag("allow_bluetooth_mic", bool(allowed))


# ── Audio Ducking Settings ──────────────────────────────────────────────────


def get_ducking_enabled() -> bool:
    """Whether JARVIS ducks background applications while speaking. Default True on Windows."""
    import platform

    default = platform.system() == "Windows"
    return bool(load_api_keys().get("ducking_enabled", default))


def save_ducking_enabled(enabled: bool) -> None:
    _save_flag("ducking_enabled", bool(enabled))


def get_spotify_ducking_enabled() -> bool:
    """Whether JARVIS ducks Spotify while speaking/listening. Default True."""
    return bool(load_api_keys().get("spotify_ducking", True))


def save_spotify_ducking_enabled(enabled: bool) -> None:
    _save_flag("spotify_ducking", bool(enabled))


def get_ducking_level() -> int:
    """Target percentage volume for background apps while ducking (default 25%)."""
    val = load_api_keys().get("ducking_level", 25)
    try:
        lvl = int(val)
        return max(0, min(100, lvl))
    except (ValueError, TypeError):
        return 25


def save_ducking_level(level: int) -> None:
    try:
        lvl = max(0, min(100, int(level)))
    except (ValueError, TypeError):
        lvl = 25
    _patch_config(ducking_level=lvl)


_DEFAULT_DUCKING_EXCLUDES = [
    "teams.exe",
    "ms-teams.exe",
    "zoom.exe",
    "discord.exe",
    "skype.exe",
    "slack.exe",
]


def get_ducking_exclude_apps() -> list[str]:
    """List of executable process names that audio ducking will never attenuate."""
    val = load_api_keys().get("ducking_exclude_apps")
    if isinstance(val, list) and val:
        return [str(x).strip().lower() for x in val if str(x).strip()]
    return list(_DEFAULT_DUCKING_EXCLUDES)


def save_ducking_exclude_apps(apps: list[str]) -> None:
    cleaned = [str(x).strip().lower() for x in (apps or []) if str(x).strip()]
    _patch_config(ducking_exclude_apps=cleaned)


def get_plugin_enabled(plugin_name: str) -> bool:
    """Plugins are enabled by default the moment they're discovered (opt-out model)."""
    return load_api_keys().get("plugins_enabled", {}).get(plugin_name, True)


# ── Per-plugin settings ("tokens" / connection details) ───────────────────────
# Generic store so a plugin can declare its own config fields (PLUGIN_SETTINGS)
# and the settings UI renders + persists them WITHOUT any core edit — keeping the
# drop-in model intact. Values live under plugin_config[<namespace>][<key>].
# A namespace defaults to the plugin name, but a suite of plugins (e.g. the
# several printer plugins) can share ONE namespace.
def get_plugin_config(namespace: str) -> dict:
    """All stored values for a namespace (empty dict if none set yet)."""
    cfg = load_api_keys().get("plugin_config")
    val = cfg.get(namespace) if isinstance(cfg, dict) else None
    return dict(val) if isinstance(val, dict) else {}


def get_plugin_setting(namespace: str, key: str, default=None):
    """A single value from a namespace, or `default` if unset."""
    return get_plugin_config(namespace).get(key, default)


def save_plugin_config(namespace: str, values: dict) -> None:
    """Merge `values` into a namespace's stored config (read-modify-write, like
    every other helper here). Only the provided keys are touched."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    pc = data.get("plugin_config")
    if not isinstance(pc, dict):
        pc = {}
    cur = pc.get(namespace)
    if not isinstance(cur, dict):
        cur = {}
    cur.update(values)
    pc[namespace] = cur
    data["plugin_config"] = pc
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


def save_plugin_enabled(plugin_name: str, enabled: bool) -> None:
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    plugins_cfg = data.get("plugins_enabled")
    if not isinstance(plugins_cfg, dict):
        plugins_cfg = {}
    plugins_cfg[plugin_name] = enabled
    data["plugins_enabled"] = plugins_cfg
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Providers: local STT/LLM/TTS and non-Gemini APIs ─────────────────────────
# Stored here rather than in a file of their own, for the same reason plugin
# settings are: one config to back up, one already in .gitignore, one place a
# user knows to look.
#
# The important property is what happens when nobody has configured anything.
# `get_provider_mode()` returns "gemini" on a config that has never heard of
# providers, and every caller checks that BEFORE importing the providers
# package — so an ordinary install never executes a line of it. This is the
# whole basis of the claim that the folder costs nothing when unused.
PROVIDER_MODE_GEMINI = "gemini"  # the conversation runs on the Live API
PROVIDER_MODE_PIPELINE = "pipeline"  # STT -> LLM -> TTS, assembled from providers


def _upgrade_ids(block: dict) -> dict:
    """Give every catalog service its own id and its own stored settings.

    One provider serves Ollama, OpenAI, MiniMax and a dozen more, and they used
    to share ONE block of settings under "openai_compat" — so the fallback and
    ② THINKING could not be two different services, picking one overwrote the
    other's address, and an API key typed for MiniMax was sent to OpenAI after
    a switch. Each service is now "<provider>@<entry>", e.g.
    "openai_compat@minimax", with settings of its own.

    An older config is converted as it is read, not by a migration step: the
    shared block moves to the service its "catalog" key names (its key belonged
    to that service and nothing else), and every reference to it follows.
    Writing the providers block back persists it; until then nothing on disk
    changes."""
    creds = block.get("creds")
    if not isinstance(creds, dict):
        return block
    creds = dict(creds)
    moved: dict = {}
    for pid, cfg in list(creds.items()):
        if "@" in pid or not isinstance(cfg, dict):
            continue
        eid = str(cfg.get("catalog") or "").strip()
        if not eid:
            continue
        new = f"{pid}@{eid}"
        creds.setdefault(new, dict(cfg))
        del creds[pid]
        moved[pid] = new
    if not moved:
        return block
    block = dict(block)
    block["creds"] = creds
    pipe = block.get("pipeline")
    if isinstance(pipe, dict):
        block["pipeline"] = {k: moved.get(v, v) for k, v in pipe.items()}
    for key in ("sidecar", "coding"):
        if block.get(key) in moved:
            block[key] = moved[block[key]]
    return block


def get_providers() -> dict:
    """The whole providers block, or an empty dict."""
    val = load_api_keys().get("providers")
    return _upgrade_ids(dict(val)) if isinstance(val, dict) else {}


ENGINE_GEMINI_LIVE = "gemini_live"
ENGINE_LOCAL = "local"


def get_provider_mode() -> str:
    """Which engine holds the conversation: 'gemini' | 'pipeline'. Defaults to Gemini Live."""
    mode = str(get_providers().get("mode", "") or "").strip().lower()
    if mode in (ENGINE_LOCAL, "pipeline"):
        return PROVIDER_MODE_PIPELINE
    return PROVIDER_MODE_GEMINI


def get_active_engine() -> str:
    """Return the active conversation engine: 'gemini_live' | 'local' (defaults to 'gemini_live')."""
    return ENGINE_LOCAL if get_provider_mode() == PROVIDER_MODE_PIPELINE else ENGINE_GEMINI_LIVE


def set_active_engine(engine: str) -> None:
    """Set the active conversation engine ('gemini_live' | 'local')."""
    eng = str(engine or "").strip().lower()
    if eng in (ENGINE_LOCAL, "pipeline", "local_brain", "ollama"):
        save_provider_mode(PROVIDER_MODE_PIPELINE)
    else:
        save_provider_mode(PROVIDER_MODE_GEMINI)


def get_audio_destination_label() -> str:
    """Return honest privacy description of where microphone audio is routed."""
    if get_active_engine() == ENGINE_GEMINI_LIVE:
        return "Google (Gemini Live WebSocket)"
    pipe = get_pipeline()
    stt_id = str(pipe.get("stt") or "").strip().lower()
    if not stt_id or "local" in stt_id or "whisper" in stt_id:
        return "Local only (Whisper on CPU, nothing leaves this machine)"
    return f"Hosted API ({stt_id})"


def _detect_ollama_model(timeout: float = 1.0) -> str:
    """Detect available models from local Ollama instance, prioritizing qwen3:8b and qwen3.5:4b."""
    try:
        import urllib.request
        import json
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", headers={"User-Agent": "Jarvis"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            models = [str(m.get("name", "")).strip() for m in data.get("models", []) if m.get("name")]
            if not models:
                return "qwen3:8b"
            for target in ("qwen3:8b", "qwen3.5:4b", "qwen3:4b", "qwen", "gemma", "llama"):
                for m in models:
                    if target in m.lower():
                        return m
            return models[0]
    except Exception:
        return "qwen3:8b"


def get_ollama_models_details(timeout: float = 1.5) -> list[dict]:
    """Fetch installed models from local Ollama instance with specs and capabilities."""
    try:
        import urllib.request
        import json
        req = urllib.request.Request("http://127.0.0.1:11434/api/tags", headers={"User-Agent": "Jarvis"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            out = []
            for m in data.get("models", []):
                name = str(m.get("name", "")).strip()
                if not name:
                    continue
                size_bytes = m.get("size", 0)
                size_gb = f"{size_bytes / (1024**3):.1f} GB" if size_bytes else "Unknown"
                details = m.get("details", {}) or {}
                params = details.get("parameter_size", "")
                quant = details.get("quantization_level", "")
                caps = m.get("capabilities", []) or []
                caps_str = ", ".join(c.title() for c in caps if c != "completion") or "General"
                is_rec = any(r in name.lower() for r in ("qwen3:8b", "qwen3.5:4b"))
                out.append({
                    "name": name,
                    "size": size_gb,
                    "params": params,
                    "quant": quant,
                    "capabilities": caps_str,
                    "recommended": is_rec,
                })
            return out
    except Exception:
        return []


def configure_local_ollama_model(model_name: str) -> None:
    """Configure local Ollama provider to run the specified model with appropriate tool budget."""
    model_name = str(model_name or "").strip()
    if not model_name:
        model_name = _detect_ollama_model()
    ollama_cfg = get_provider_config("openai_compat@ollama")
    m_low = model_name.lower()
    is_small = any(s in m_low for s in ("4b", "3b", "2b", "1b"))
    save_provider_config("openai_compat@ollama", {
        "base_url": ollama_cfg.get("base_url") or "http://127.0.0.1:11434/v1",
        "model": model_name,
        "max_tools": "10" if is_small else "14",
        "max_tool_chars": "8000" if is_small else "12000",
        "timeout": 60.0,
    })
    ensure_local_pipeline_configured()


def ensure_local_pipeline_configured() -> None:
    """Ensure pipeline slots point to local providers only (Ollama, Whisper, Piper/System).
    Never points to a hosted third-party provider."""
    pipe = get_pipeline()
    updated = False
    stt = str(pipe.get("stt") or "").strip().lower()
    if not stt or "eleven" in stt or "cloud" in stt:
        pipe["stt"] = "whisper"
        updated = True
    llm = str(pipe.get("llm") or "").strip().lower()
    if not llm or not any(x in llm for x in ("ollama", "lmstudio", "llamacpp", "vllm", "jan")):
        pipe["llm"] = "openai_compat@ollama"
        updated = True
    tts = str(pipe.get("tts") or "").strip().lower()
    if not tts or "eleven" in tts:
        pipe["tts"] = "piper"
        updated = True

    # Ensure Ollama has base_url and model configured in creds
    ollama_cfg = get_provider_config("openai_compat@ollama")
    model_name = ollama_cfg.get("model") or _detect_ollama_model() or "qwen3:8b"
    save_provider_config("openai_compat@ollama", {
        "base_url": ollama_cfg.get("base_url") or "http://127.0.0.1:11434/v1",
        "model": model_name,
        "max_tools": ollama_cfg.get("max_tools") or ("10" if "4b" in model_name else "14"),
        "max_tool_chars": ollama_cfg.get("max_tool_chars") or ("8000" if "4b" in model_name else "12000"),
        "timeout": ollama_cfg.get("timeout") or 60.0,
    })

    if updated:
        save_providers(pipeline=pipe)


def get_provider_config(provider_id: str) -> dict:
    """Stored settings for one provider — address, model, key, limits."""
    creds = get_providers().get("creds")
    val = creds.get(provider_id) if isinstance(creds, dict) else None
    cfg = dict(val) if isinstance(val, dict) else {}
    if "ollama" in str(provider_id).lower():
        if not cfg.get("base_url"):
            cfg["base_url"] = "http://127.0.0.1:11434/v1"
        if not cfg.get("model"):
            cfg["model"] = _detect_ollama_model()
        if not cfg.get("timeout"):
            cfg["timeout"] = 60.0
    return cfg


def get_pipeline() -> dict:
    """Which provider fills each slot of the pipeline engine."""
    val = get_providers().get("pipeline")
    return dict(val) if isinstance(val, dict) else {}


def get_sidecar_provider() -> str:
    """The provider id used for one-shot calls when Gemini cannot answer them,
    or '' for none.

    Separate from the conversation on purpose: these are different jobs with
    different failure modes. Gemini's Live quota and its text quota are separate
    pools, and on the free tier it is the text pool that runs out first — which
    kills document reading, screen reasoning and code generation while the
    conversation carries on. Being able to point only those at another model,
    without changing the voice at all, is the cheapest useful thing this whole
    folder does.
    """
    return str(get_providers().get("sidecar", "") or "").strip()


def _patch_providers(**fields) -> None:
    p = get_providers()
    p.update(fields)
    _patch_config(providers=p)


def save_provider_mode(mode: str) -> None:
    mode = (mode or "").strip().lower()
    _patch_providers(mode=mode if mode in (PROVIDER_MODE_GEMINI, PROVIDER_MODE_PIPELINE) else PROVIDER_MODE_GEMINI)


def save_provider_config(provider_id: str, values: dict) -> None:
    """Merge settings for one provider. Only the given keys are touched, so the
    panel can save one field without reading and rewriting the rest."""
    p = get_providers()
    creds = p.get("creds")
    if not isinstance(creds, dict):
        creds = {}
    cur = creds.get(provider_id)
    cur = dict(cur) if isinstance(cur, dict) else {}
    cur.update(values or {})
    creds[provider_id] = cur
    p["creds"] = creds
    _patch_config(providers=p)


def save_pipeline(stt: str = None, llm: str = None, tts: str = None) -> None:
    """Set one or more pipeline slots. `None` leaves a slot alone; '' clears it."""
    p = get_providers()
    pipe = p.get("pipeline")
    pipe = dict(pipe) if isinstance(pipe, dict) else {}
    for slot, value in (("stt", stt), ("llm", llm), ("tts", tts)):
        if value is not None:
            pipe[slot] = str(value).strip()
    p["pipeline"] = pipe
    _patch_config(providers=p)


def save_sidecar_provider(provider_id: str) -> None:
    _patch_providers(sidecar=(provider_id or "").strip())


def get_coding_provider() -> str:
    """The service dev_agent writes code with, or '' to use whatever answers
    background requests.

    Its own setting because coding is the one background job where the model
    matters most and the request is longest — somebody may well want a strong
    coding model there and something cheap and fast for reading the screen."""
    return str(get_providers().get("coding", "") or "").strip()


def save_coding_provider(provider_id: str) -> None:
    _patch_providers(coding=(provider_id or "").strip())


def get_provider_fallback_enabled() -> bool:
    """Return whether fallback to alternative/local LLM providers is enabled (default False)."""
    return bool(load_api_keys().get("provider_fallback_enabled", False))


def set_provider_fallback_enabled(enabled: bool) -> None:
    """Configure whether fallback to alternative/local LLM providers is enabled."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["provider_fallback_enabled"] = bool(enabled)
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_sidecar_first() -> bool:
    """Whether the side-call provider is tried BEFORE Gemini rather than after.

    Off by default: measured in core/gemini.py, the Gemini rungs answer a short
    request in well under a second, and a local model on ordinary hardware does
    not. On means something specific — 'I would rather this stayed on my
    machine, and I accept it being slower' — so it is a choice someone makes,
    never a default they inherit.
    """
    return bool(get_providers().get("sidecar_first", False))


def save_sidecar_first(enabled: bool) -> None:
    _patch_providers(sidecar_first=bool(enabled))


def save_providers(
    mode: str = None,
    pipeline: dict = None,
    creds: dict = None,
    sidecar: str = None,
    sidecar_first: bool = None,
    coding: str = None,
) -> None:
    """Write the whole providers block in ONE file write.

    The settings panel used to call five setters in a row — one per provider's
    credentials, then the mode, then the pipeline, then the two side-call
    keys — and every one of them was a separate read-modify-write of
    api_keys.json. Five reads and five writes of the same file, in sequence,
    while the panel's own APPLY was already triggering a reconnect that makes
    main.py write to it too. Any interleaving loses whichever key was written
    first, and the one people noticed was the mode: set MY OWN SETUP, save,
    reopen, and it says Gemini again.

    `None` leaves a section alone; `creds` is merged per provider so a panel
    that only edited one does not have to send the others.
    """
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}

    block = data.get("providers")
    block = _upgrade_ids(dict(block)) if isinstance(block, dict) else {}

    if mode is not None:
        m = str(mode).strip().lower()
        block["mode"] = m if m in (PROVIDER_MODE_GEMINI, PROVIDER_MODE_PIPELINE) else PROVIDER_MODE_GEMINI
    if pipeline is not None:
        current = block.get("pipeline")
        current = dict(current) if isinstance(current, dict) else {}
        current.update({k: str(v or "").strip() for k, v in pipeline.items()})
        block["pipeline"] = current
    if creds is not None:
        store = block.get("creds")
        store = dict(store) if isinstance(store, dict) else {}
        for pid, values in (creds or {}).items():
            one = store.get(pid)
            one = dict(one) if isinstance(one, dict) else {}
            one.update(values or {})
            store[pid] = one
        block["creds"] = store
    if sidecar is not None:
        block["sidecar"] = str(sidecar or "").strip()
    if sidecar_first is not None:
        block["sidecar_first"] = bool(sidecar_first)
    if coding is not None:
        block["coding"] = str(coding or "").strip()

    data["providers"] = block
    CONFIG_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")


# ── Browser Engine & Dedicated Profile Directory ──────────────────────────────
DEFAULT_BROWSER_ENGINE = "chrome"
VALID_BROWSER_ENGINES = ("chrome",)


def get_browser_engine() -> str:
    """Return the configured browser engine (always 'chrome', Edge is disallowed)."""
    val = load_api_keys().get("browser_engine")
    if isinstance(val, str):
        v = val.strip().lower()
        if v in VALID_BROWSER_ENGINES:
            return v
    return DEFAULT_BROWSER_ENGINE


def save_browser_engine(engine: str) -> None:
    """Persist browser engine selection ('chrome'). Edge is disabled."""
    e = str(engine or "").strip().lower()
    _save_flag("browser_engine", e if e in VALID_BROWSER_ENGINES else DEFAULT_BROWSER_ENGINE)


# ── Hybrid Browser Provider Configuration (Ego Lite + Chrome) ─────────────────
DEFAULT_BROWSER_PROVIDER = "ego"
DEFAULT_BROWSER_FALLBACK = "chrome"
VALID_BROWSER_PROVIDERS = ("ego", "chrome", "cdp")
VALID_BROWSER_MODES = ("auto", "manual")
VALID_ALLOWED_BROWSERS = ("ego", "chrome")


def _normalize_allowed_browser(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    v = value.strip().lower()
    if v == "cdp":
        v = "chrome"
    if v in VALID_ALLOWED_BROWSERS:
        return v
    return None


def get_explicit_allowed_browser() -> Optional[str]:
    """Return the explicitly configured allowed browser ('ego' or 'chrome'), or None if unset."""
    return _normalize_allowed_browser(load_api_keys().get("allowed_browser"))


def get_allowed_browser() -> str:
    """Return the effective allowed browser ('ego' or 'chrome')."""
    explicit = get_explicit_allowed_browser()
    if explicit:
        return explicit
    pref = _normalize_allowed_browser(get_browser_provider_config().get("preferred"))
    return pref or DEFAULT_BROWSER_PROVIDER


def save_allowed_browser(browser: str) -> str:
    """Persist the single allowed browser ('ego' or 'chrome') and lock provider config to it."""
    normalized = _normalize_allowed_browser(browser)
    if not normalized:
        raise ValueError(f"Invalid browser '{browser}'. Must be 'ego' or 'chrome'.")
    _save_flag("allowed_browser", normalized)
    save_browser_provider_config(
        preferred=normalized,
        fallback=normalized,
        auto_fallback=False,
        mode="manual",
    )
    return normalized


def get_browser_provider_config() -> dict[str, Any]:
    """
    Return browser provider configuration:
      preferred: 'ego' | 'chrome' | 'cdp' (default: 'ego')
      fallback: 'chrome' | 'cdp' (default: 'chrome')
      auto_fallback: bool (default: True)
      mode: 'auto' | 'manual' (default: 'auto')
    """
    cfg = load_api_keys().get("browser_provider")
    if not isinstance(cfg, dict):
        cfg = {}
    preferred = str(cfg.get("preferred", DEFAULT_BROWSER_PROVIDER)).strip().lower()
    if preferred not in VALID_BROWSER_PROVIDERS:
        preferred = DEFAULT_BROWSER_PROVIDER
    fallback = str(cfg.get("fallback", DEFAULT_BROWSER_FALLBACK)).strip().lower()
    if fallback not in VALID_BROWSER_PROVIDERS:
        fallback = DEFAULT_BROWSER_FALLBACK
    auto_fallback = bool(cfg.get("auto_fallback", True))
    mode = str(cfg.get("mode", "auto")).strip().lower()
    if mode not in VALID_BROWSER_MODES:
        mode = "auto"
    return {
        "preferred": preferred,
        "fallback": fallback,
        "auto_fallback": auto_fallback,
        "mode": mode,
    }


def save_browser_provider_config(
    preferred: Optional[str] = None,
    fallback: Optional[str] = None,
    auto_fallback: Optional[bool] = None,
    mode: Optional[str] = None,
) -> None:
    """Persist browser provider configuration changes."""
    current = get_browser_provider_config()
    if preferred is not None:
        p = str(preferred).strip().lower()
        if p in VALID_BROWSER_PROVIDERS:
            current["preferred"] = p
    if fallback is not None:
        f = str(fallback).strip().lower()
        if f in VALID_BROWSER_PROVIDERS:
            current["fallback"] = f
    if auto_fallback is not None:
        current["auto_fallback"] = bool(auto_fallback)
    if mode is not None:
        m = str(mode).strip().lower()
        if m in VALID_BROWSER_MODES:
            current["mode"] = m
    _save_flag("browser_provider", current)


DEFAULT_EGO_SPACE_NAME = "JARVIS Workspace"
DEFAULT_MAX_JARVIS_TABS = 8
DEFAULT_EGO_HEALTH_TTL_SECONDS = 15.0
DEFAULT_EGO_OPEN_TIMEOUT_SECONDS = 15.0


def get_ego_space_config() -> dict[str, Any]:
    """Return hot-reloaded Ego space configuration from mtime-cached config."""
    data = load_api_keys()
    space_name = str(data.get("ego_space_name") or DEFAULT_EGO_SPACE_NAME).strip() or DEFAULT_EGO_SPACE_NAME
    raw_id = data.get("ego_space_id")
    space_id: Any = None
    if raw_id not in (None, "", "YOUR_EGO_SPACE_ID"):
        space_id = raw_id
    try:
        max_tabs = max(1, int(data.get("max_jarvis_tabs", DEFAULT_MAX_JARVIS_TABS)))
    except (TypeError, ValueError):
        max_tabs = DEFAULT_MAX_JARVIS_TABS
    try:
        health_ttl = max(0.5, float(data.get("ego_health_ttl_seconds", DEFAULT_EGO_HEALTH_TTL_SECONDS)))
    except (TypeError, ValueError):
        health_ttl = DEFAULT_EGO_HEALTH_TTL_SECONDS
    try:
        open_timeout = max(1.0, float(data.get("ego_open_timeout_seconds", DEFAULT_EGO_OPEN_TIMEOUT_SECONDS)))
    except (TypeError, ValueError):
        open_timeout = DEFAULT_EGO_OPEN_TIMEOUT_SECONDS
    return {
        "ego_space_name": space_name,
        "ego_space_id": space_id,
        "max_jarvis_tabs": max_tabs,
        "ego_health_ttl_seconds": health_ttl,
        "ego_open_timeout_seconds": open_timeout,
    }


def save_ego_space_id(space_id: Any, space_name: Optional[str] = None) -> None:
    """Persist the authoritative JARVIS Ego space ID (and optional name) to config."""
    ensure_config_dir()
    data: dict = {}
    if CONFIG_FILE.exists():
        try:
            data = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            data = {}
    data["ego_space_id"] = space_id
    if space_name:
        data["ego_space_name"] = str(space_name).strip()
    CONFIG_FILE.write_text(json.dumps(data, indent=2), encoding="utf-8")


def get_default_browser_profile_dir(engine: Optional[str] = None) -> Path:
    """Return the sensible default dedicated profile directory for the given engine and OS."""
    eng = (engine or get_browser_engine()).lower()
    sys_name = platform.system()

    if eng == "edge":
        if sys_name == "Windows":
            return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Microsoft" / "Edge" / "JarvisProfile"
        elif sys_name == "Darwin":
            return Path.home() / "Library" / "Application Support" / "Microsoft Edge-Jarvis"
        else:
            return Path.home() / ".config" / "microsoft-edge-jarvis"
    else:
        if sys_name == "Windows":
            return Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "Google" / "Chrome" / "JarvisProfile"
        elif sys_name == "Darwin":
            return Path.home() / "Library" / "Application Support" / "Google" / "Chrome-Jarvis"
        else:
            return Path.home() / ".config" / "google-chrome-jarvis"


def get_system_default_data_dirs(engine: Optional[str] = None) -> list[Path]:
    """Return standard user data directories for the browser that must NEVER be used for Jarvis."""
    eng = (engine or get_browser_engine()).lower()
    sys_name = platform.system()
    dirs = []
    if eng == "edge":
        if sys_name == "Windows":
            dirs.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft" / "Edge" / "User Data")
        elif sys_name == "Darwin":
            dirs.append(Path.home() / "Library" / "Application Support" / "Microsoft Edge")
        else:
            dirs.append(Path.home() / ".config" / "microsoft-edge")
    else:
        if sys_name == "Windows":
            dirs.append(Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "User Data")
        elif sys_name == "Darwin":
            dirs.append(Path.home() / "Library" / "Application Support" / "Google" / "Chrome")
        else:
            dirs.append(Path.home() / ".config" / "google-chrome")
            dirs.append(Path.home() / ".config" / "chromium")
    return dirs


def validate_browser_profile_dir(path: Path | str, engine: Optional[str] = None) -> tuple[bool, str]:
    """Ensure the path is a safe, dedicated directory and does not resolve to the user's default data dir."""
    if not path:
        return False, "Browser profile directory path cannot be empty."
    try:
        resolved = Path(path).expanduser().resolve()
    except Exception as e:
        return False, f"Invalid path format: {e}"

    default_dirs = get_system_default_data_dirs(engine)
    for d in default_dirs:
        try:
            d_res = d.expanduser().resolve()
            if resolved == d_res:
                return False, f"Refusing to launch against user's default browser data directory ({resolved}). A dedicated profile directory is strictly required."
            if resolved == (d_res / "Default"):
                return False, f"Refusing to launch against user's default profile directory ({resolved}). A dedicated profile directory is strictly required."
        except Exception:
            continue

    return True, ""


def get_browser_profile_dir() -> Path:
    """Return configured or default dedicated browser profile directory."""
    raw = load_api_keys().get("browser_profile_dir")
    engine = get_browser_engine()
    if raw and isinstance(raw, str) and raw.strip():
        candidate = Path(raw.strip()).expanduser()
        valid, _ = validate_browser_profile_dir(candidate, engine)
        if valid:
            return candidate
    return get_default_browser_profile_dir(engine)


def save_browser_profile_dir(path: str | Path) -> None:
    """Persist browser_profile_dir if valid, refusing default user data directory."""
    p = Path(path).expanduser()
    valid, err = validate_browser_profile_dir(p, get_browser_engine())
    if not valid:
        raise ValueError(err)
    _save_flag("browser_profile_dir", str(p))


def get_confirmation_tiers() -> dict:
    """Return user-configured action risk tier overrides."""
    return load_api_keys().get("confirmation_tiers", {})


def save_confirmation_tiers(tiers: dict) -> None:
    """Persist user-configured action risk tier overrides."""
    if not isinstance(tiers, dict):
        raise ValueError("confirmation_tiers must be a dictionary")
    _save_flag("confirmation_tiers", tiers)


def get_stt_languages() -> list[str]:
    """Return user-configured STT languages (default: ['en'])."""
    raw = load_api_keys().get("stt_languages")
    if isinstance(raw, list) and raw:
        cleaned = [str(l).strip().lower() for l in raw if str(l).strip()]
        if cleaned:
            return cleaned
    return ["en"]


def save_stt_languages(languages: list[str]) -> None:
    """Persist user-configured STT languages."""
    if not isinstance(languages, list):
        raise ValueError("stt_languages must be a list of language codes")
    cleaned = [str(l).strip().lower() for l in languages if str(l).strip()]
    _save_flag("stt_languages", cleaned or ["en"])


# ── Permission Settings & Policy Overrides ───────────────────────────────────

def get_permission_settings() -> dict:
    """Return user-configured permission policy settings."""
    raw = load_api_keys().get("permission_settings")
    if isinstance(raw, dict):
        return raw
    return {"overrides": {}, "timed_allows": {}}


def save_permission_settings(settings: dict) -> None:
    """Persist permission policy settings to config/api_keys.json."""
    if not isinstance(settings, dict):
        raise ValueError("permission_settings must be a dictionary")
    _save_flag("permission_settings", settings)


def get_permission_policy_override(permission_id: str) -> Optional[str]:
    """Return policy override ('ASK', 'ALLOW', 'DENY') for a permission ID, if any."""
    settings = get_permission_settings()
    overrides = settings.get("overrides", {})
    val = overrides.get(str(permission_id or "").strip())
    return str(val).upper() if val else None


def set_permission_policy_override(permission_id: str, policy: str) -> None:
    """Save policy override ('ASK', 'ALLOW', 'DENY') for a permission ID."""
    clean_id = str(permission_id or "").strip()
    clean_pol = str(policy or "").strip().upper()
    if clean_pol not in ("ASK", "ALLOW", "DENY"):
        raise ValueError(f"Invalid policy '{policy}'. Must be ASK, ALLOW, or DENY.")
    settings = dict(get_permission_settings())
    overrides = dict(settings.get("overrides", {}))
    overrides[clean_id] = clean_pol
    settings["overrides"] = overrides
    save_permission_settings(settings)


def reset_permission_settings() -> None:
    """Reset all permission overrides and timed allows to defaults."""
    settings = {"overrides": {}, "timed_allows": {}}
    save_permission_settings(settings)


# ── System Operating Modes Configuration (Focus Mode & English Practice) ─────

DEFAULT_MODES_CONFIG = {
    "active_mode": None,
    "modes": {
        "focus": {
            "name": "Focus Mode",
            "description": "Block distracting apps, adult sites, and distractions during deep work",
            "always_allowed_apps": [
                "Code",
                "Antigravity IDE",
                "GitHubDesktop",
                "Notion",
                "Obsidian",
            ],
            "blocked_apps": ["Instagram"],
            "blocked_domains": [
                "instagram.com",
                "www.instagram.com",
                "i.instagram.com",
                "cdninstagram.com",
            ],
            "block_adult_content": True,
            "enable_family_dns": False,
            "close_browser_tabs": True,
            "poll_interval_seconds": 2.5,
        },
        "english_practice": {
            "name": "English Placement Practice Mode",
            "description": "Practice conversational and interview English for campus placements",
            "scenario": "self_intro",
            "feedback_style": "after_answer",  # after_answer | end_of_session | on_request
            "silence_threshold_ms": 3500,
            "filler_words_tracking": True,
        },
    },
}


def get_modes_config() -> dict:
    """Return user-configured operating modes configuration with fallback to defaults."""
    raw = load_api_keys().get("modes_config")
    if not isinstance(raw, dict):
        return dict(DEFAULT_MODES_CONFIG)
    cfg = dict(DEFAULT_MODES_CONFIG)
    cfg.update(raw)
    # Ensure modes map exists
    if "modes" not in cfg or not isinstance(cfg["modes"], dict):
        cfg["modes"] = dict(DEFAULT_MODES_CONFIG["modes"])
    else:
        for k, v in DEFAULT_MODES_CONFIG["modes"].items():
            if k not in cfg["modes"] or not isinstance(cfg["modes"][k], dict):
                cfg["modes"][k] = dict(v)
            else:
                merged_entry = dict(v)
                merged_entry.update(cfg["modes"][k])
                cfg["modes"][k] = merged_entry
    return cfg


def save_modes_config(config: dict) -> None:
    """Persist modes configuration to config/api_keys.json."""
    if not isinstance(config, dict):
        raise ValueError("modes_config must be a dictionary")
    _save_flag("modes_config", config)


def get_active_mode() -> Optional[str]:
    """Return ID of currently active mode ('focus', 'english_practice'), or None."""
    cfg = get_modes_config()
    act = cfg.get("active_mode")
    return str(act).strip() if act else None


def set_active_mode(mode_id: Optional[str]) -> None:
    """Set and persist the currently active mode ID."""
    cfg = get_modes_config()
    clean = str(mode_id).strip() if mode_id else None
    cfg["active_mode"] = clean
    save_modes_config(cfg)


def get_mode_settings(mode_id: str) -> dict:
    """Return settings for a specific mode by ID."""
    cfg = get_modes_config()
    modes = cfg.get("modes", {})
    return dict(modes.get(str(mode_id).strip(), {}))


def update_mode_settings(mode_id: str, settings: dict) -> None:
    """Update settings for a specific mode by ID."""
    if not isinstance(settings, dict):
        raise ValueError("Mode settings must be a dictionary")
    cfg = get_modes_config()
    modes = dict(cfg.get("modes", {}))
    cur = dict(modes.get(str(mode_id).strip(), {}))
    cur.update(settings)
    modes[str(mode_id).strip()] = cur
    cfg["modes"] = modes
    save_modes_config(cfg)


# ── STT Vocabulary & Recognition Settings ────────────────────────────────────
DEFAULT_STT_HOTWORDS = [
    "Jarvis",
    "VS Code",
    "GitHub",
    "Antigravity",
    "Python",
    "API",
    "algorithm",
    "placement interview",
    "Mark LVI",
]


def get_stt_hotwords() -> list[str]:
    """Return user-configured custom vocabulary/hotwords for STT prompt priming."""
    raw = load_api_keys().get("stt_hotwords")
    if isinstance(raw, list) and raw:
        cleaned = [str(w).strip() for w in raw if str(w).strip()]
        if cleaned:
            return cleaned
    return list(DEFAULT_STT_HOTWORDS)


def save_stt_hotwords(words: list[str]) -> None:
    """Persist user-configured STT hotwords."""
    if not isinstance(words, list):
        raise ValueError("stt_hotwords must be a list of strings")
    cleaned = []
    seen = set()
    for w in words:
        item = str(w).strip()
        if item and item.lower() not in seen:
            seen.add(item.lower())
            cleaned.append(item)
    _save_flag("stt_hotwords", cleaned or list(DEFAULT_STT_HOTWORDS))


def add_stt_hotword(word: str) -> bool:
    """Add a new word/phrase to STT vocabulary. Returns True if added, False if duplicate."""
    w = str(word or "").strip()
    if not w:
        return False
    current = get_stt_hotwords()
    if any(c.lower() == w.lower() for c in current):
        return False
    current.append(w)
    save_stt_hotwords(current)
    return True


def remove_stt_hotword(word: str) -> bool:
    """Remove a word/phrase from STT vocabulary. Returns True if removed."""
    w = str(word or "").strip().lower()
    if not w:
        return False
    current = get_stt_hotwords()
    filtered = [c for c in current if c.lower() != w]
    if len(filtered) != len(current):
        save_stt_hotwords(filtered)
        return True
    return False


def get_stt_initial_prompt() -> str:
    """Format configured STT vocabulary into a short prompt for Whisper priming.
    Kept concise because overly long prompts degrade Whisper transcription accuracy.
    """
    words = get_stt_hotwords()
    if not words:
        return ""
    # Cap to first 25 words to avoid prompt degradation
    trimmed = words[:25]
    return ", ".join(trimmed) + "."


def is_stt_hybrid_mode() -> bool:
    """Return whether optional hybrid STT mode (cloud fallback) is enabled."""
    return bool(load_api_keys().get("stt_hybrid_mode", False))


def set_stt_hybrid_mode(enabled: bool) -> None:
    """Configure optional hybrid STT mode."""
    _save_flag("stt_hybrid_mode", bool(enabled))


DEFAULT_PHONE_LINK_SETTINGS: dict[str, Any] = {
    "calls": False,
    "messages": False,
    "notifications": False,
    "photos": False,
    "apps": False,
    "watcher": False,
    "share_photo": False,
    "delete_photo": False,
    "dial_via_tel_uri": False,
    "rate_limit_per_min": 5,
    "emergency_numbers": ["112", "100", "101", "102", "108", "911", "999"],
    "approved_folders": [],
}


def get_phone_link_settings() -> dict[str, Any]:
    """Return Microsoft Phone Link feature flags and safety settings (all groups disabled by default)."""
    raw = load_api_keys().get("phone_link")
    out = dict(DEFAULT_PHONE_LINK_SETTINGS)
    out["emergency_numbers"] = list(DEFAULT_PHONE_LINK_SETTINGS["emergency_numbers"])
    out["approved_folders"] = list(DEFAULT_PHONE_LINK_SETTINGS["approved_folders"])
    if isinstance(raw, dict):
        for key in (
            "calls",
            "messages",
            "notifications",
            "photos",
            "apps",
            "watcher",
            "share_photo",
            "delete_photo",
            "dial_via_tel_uri",
        ):
            if key in raw:
                out[key] = bool(raw[key])
        if "rate_limit_per_min" in raw:
            try:
                out["rate_limit_per_min"] = max(1, min(int(raw["rate_limit_per_min"]), 60))
            except (TypeError, ValueError):
                pass
        if isinstance(raw.get("emergency_numbers"), list):
            extra = [str(n).strip() for n in raw["emergency_numbers"] if str(n).strip()]
            merged = list(dict.fromkeys(out["emergency_numbers"] + extra))
            out["emergency_numbers"] = merged
        if isinstance(raw.get("approved_folders"), list):
            out["approved_folders"] = [str(p).strip() for p in raw["approved_folders"] if str(p).strip()]
    return out


def save_phone_link_settings(values: dict[str, Any]) -> None:
    """Persist Microsoft Phone Link feature flags and safety settings."""
    if not isinstance(values, dict):
        raise ValueError("phone_link settings must be a dict")
    current = get_phone_link_settings()
    for key in (
        "calls",
        "messages",
        "notifications",
        "photos",
        "apps",
        "watcher",
        "share_photo",
        "delete_photo",
        "dial_via_tel_uri",
    ):
        if key in values:
            current[key] = bool(values[key])
    if "rate_limit_per_min" in values:
        try:
            current["rate_limit_per_min"] = max(1, min(int(values["rate_limit_per_min"]), 60))
        except (TypeError, ValueError):
            pass
    if isinstance(values.get("emergency_numbers"), list):
        current["emergency_numbers"] = [
            str(n).strip() for n in values["emergency_numbers"] if str(n).strip()
        ]
    if isinstance(values.get("approved_folders"), list):
        current["approved_folders"] = [
            str(p).strip() for p in values["approved_folders"] if str(p).strip()
        ]
    _save_flag("phone_link", current)


def is_phone_link_feature_enabled(group: str) -> bool:
    """Return True only when the named Phone Link feature group is explicitly enabled."""
    return bool(get_phone_link_settings().get(str(group or "").strip().lower(), False))





_STARTUP_ACTION_DEFAULTS = {
    "greeting": True,
    "news": True,
    "task_reminder": True,
    "classroom_assessments": True,
    "check_gmail": True,
    "gmail_accounts": [],
    "order": ["greeting", "task_reminder", "classroom_assessments", "check_gmail", "news"],
}

GOOGLE_ACCOUNTS_METADATA: dict[str, dict[str, str]] = {}


def get_google_accounts_metadata() -> dict[str, dict[str, str]]:
    """Return configured Google account metadata from local config without hardcoded emails."""
    raw = get_plugin_setting("startup_actions", "google_accounts_metadata", None)
    if isinstance(raw, dict) and raw:
        out: dict[str, dict[str, str]] = {}
        for k, v in raw.items():
            email = str(k or "").strip()
            if email and isinstance(v, dict):
                out[email] = {
                    "role": str(v.get("role") or "account"),
                    "access": str(v.get("access") or "apis"),
                }
        if out:
            return out
    selected = get_plugin_setting("startup_actions", "gmail_accounts", []) or []
    return {
        str(e).strip(): {"role": "account", "access": "apis"}
        for e in selected
        if str(e).strip()
    }


def get_startup_actions_config() -> dict[str, Any]:
    """Return startup action toggles and selected Gmail accounts."""
    out: dict[str, Any] = dict(_STARTUP_ACTION_DEFAULTS)
    for k, default in _STARTUP_ACTION_DEFAULTS.items():
        val = get_plugin_setting("startup_actions", k, default)
        if k in ("gmail_accounts", "order"):
            out[k] = list(val) if isinstance(val, list) else list(default)
        else:
            out[k] = bool(val)
    return out


def save_startup_actions_config(values: dict[str, Any]) -> None:
    """Persist startup action toggles and selected Gmail accounts."""
    if not isinstance(values, dict):
        raise ValueError("startup_actions must be a dict")
    current = get_startup_actions_config()
    for k in _STARTUP_ACTION_DEFAULTS:
        if k in values:
            if k in ("gmail_accounts", "order"):
                current[k] = list(values[k]) if isinstance(values[k], list) else []
            else:
                current[k] = bool(values[k])
    save_plugin_config("startup_actions", current)


_STARTUP_BRIEFING_DEFAULTS = {
    "enabled": True,
    "accounts": ["personal"],
    "lms_url": "https://classroom.google.com",
    "sections": ["assessments", "events", "mail", "news"],
    "timeout_s": 12.0,
    "max_items_per_section": 3,
    "event_window_days": 7,
}


def get_startup_briefing_config() -> dict[str, Any]:
    """Return startup_briefing configuration with defaults."""
    out = dict(_STARTUP_BRIEFING_DEFAULTS)
    for k, default in _STARTUP_BRIEFING_DEFAULTS.items():
        val = get_plugin_setting("startup_briefing", k, default)
        if val is not None:
            out[k] = val
    return out


def save_startup_briefing_config(values: dict[str, Any]) -> None:
    """Persist startup_briefing configuration."""
    if not isinstance(values, dict):
        raise ValueError("startup_briefing must be a dict")
    current = get_startup_briefing_config()
    for k in _STARTUP_BRIEFING_DEFAULTS:
        if k in values:
            current[k] = values[k]
    save_plugin_config("startup_briefing", current)


# ── Notch Panel Settings & Dock Tab Preferences ─────────────────────────────

NOTCH_ALL_TABS = (
    "home",
    "system",
    "notes",
    "timers",
    "calendar",
    "clock",
    "links",
    "screen_time",
    "media",
)

DEFAULT_NOTCH_SETTINGS: dict[str, Any] = {
    "tabs": list(NOTCH_ALL_TABS),
    "screen_time_enabled": True,
    "focus_minutes": 25,
    "break_minutes": 5,
    "focus_sessions": 4,
    "hydration_minutes": 45,
    "clock_24h": False,
    "clock_seconds": False,
    "world_clocks": [
        {"city": "New York", "tz": "America/New_York"},
        {"city": "London", "tz": "Europe/London"},
    ],
}


def get_notch_settings() -> dict[str, Any]:
    """Return mtime-cached Notch panel settings with safe defaults."""
    raw = load_api_keys().get("notch_settings")
    out: dict[str, Any] = {
        "tabs": list(DEFAULT_NOTCH_SETTINGS["tabs"]),
        "screen_time_enabled": True,
        "focus_minutes": 25,
        "break_minutes": 5,
        "focus_sessions": 4,
        "hydration_minutes": 45,
        "clock_24h": False,
        "clock_seconds": False,
        "world_clocks": [dict(c) for c in DEFAULT_NOTCH_SETTINGS["world_clocks"]],
    }
    if not isinstance(raw, dict):
        return out
    if isinstance(raw.get("tabs"), list):
        tabs = [str(t).strip().lower() for t in raw["tabs"] if str(t).strip().lower() in NOTCH_ALL_TABS]
        if "home" not in tabs:
            tabs.insert(0, "home")
        seen: list[str] = []
        for t in tabs:
            if t not in seen:
                seen.append(t)
        hidden = {str(h).strip().lower() for h in (raw.get("hidden_tabs") or [])}
        if "media" in NOTCH_ALL_TABS and "media" not in seen and "media" not in hidden:
            seen.append("media")
        out["tabs"] = seen or list(NOTCH_ALL_TABS)
    for bkey in ("screen_time_enabled", "clock_24h", "clock_seconds"):
        if bkey in raw:
            out[bkey] = bool(raw[bkey])
    for ikey, lo, hi, default_v in (
        ("focus_minutes", 5, 120, 25),
        ("break_minutes", 1, 45, 5),
        ("focus_sessions", 1, 8, 4),
        ("hydration_minutes", 10, 180, 45),
    ):
        if ikey in raw:
            try:
                out[ikey] = max(lo, min(hi, int(raw[ikey])))
            except (TypeError, ValueError):
                out[ikey] = default_v
    if isinstance(raw.get("world_clocks"), list):
        clocks: list[dict[str, str]] = []
        for item in raw["world_clocks"][:8]:
            if isinstance(item, dict) and str(item.get("city") or "").strip() and str(item.get("tz") or "").strip():
                clocks.append({"city": str(item["city"]).strip()[:40], "tz": str(item["tz"]).strip()[:64]})
        out["world_clocks"] = clocks
    return out


def save_notch_settings(values: dict[str, Any]) -> dict[str, Any]:
    """Persist updates to Notch panel settings."""
    if not isinstance(values, dict):
        raise ValueError("notch_settings must be a dict")
    current = get_notch_settings()
    merged = dict(current)
    merged.update(values)
    # Normalize via validation pass before saving
    if "tabs" in merged and isinstance(merged["tabs"], list):
        tabs = [str(t).strip().lower() for t in merged["tabs"] if str(t).strip().lower() in NOTCH_ALL_TABS]
        if "home" not in tabs:
            tabs.insert(0, "home")
        merged["tabs"] = list(dict.fromkeys(tabs)) or list(NOTCH_ALL_TABS)
        merged["hidden_tabs"] = [t for t in NOTCH_ALL_TABS if t not in merged["tabs"]]
    _save_flag("notch_settings", merged)
    return get_notch_settings()


def get_pointer_mode() -> str:
    """Return the desktop pointer interaction mode: 'quick' or 'guided'."""
    raw = str(load_api_keys().get("pointer_mode") or "quick").strip().lower()
    return raw if raw in ("quick", "guided") else "quick"


def set_pointer_mode(mode: str) -> str:
    """Persist the desktop pointer interaction mode ('quick' or 'guided')."""
    norm = str(mode or "").strip().lower()
    if norm not in ("quick", "guided"):
        raise ValueError("pointer_mode must be 'quick' or 'guided'")
    _save_flag("pointer_mode", norm)
    return norm

