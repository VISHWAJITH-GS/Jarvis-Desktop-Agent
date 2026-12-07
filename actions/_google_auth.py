"""Shared read-only Google OAuth2 credential loader for JARVIS action tools."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Optional, Tuple

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build

from memory.config_manager import get_plugin_config, redact_secret

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
TOKEN_FILE = BASE_DIR / "token.json"

TASKS_READONLY_SCOPE = "https://www.googleapis.com/auth/tasks.readonly"
TASKS_WRITE_SCOPE = "https://www.googleapis.com/auth/tasks"

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    TASKS_READONLY_SCOPE,
]


def get_google_credentials(scopes: Optional[list[str]] = None) -> Tuple[Optional[Credentials], Optional[str]]:
    """Load and refresh Google OAuth2 credentials from token.json or config."""
    target_scopes = list(scopes) if scopes else list(SCOPES)
    creds: Optional[Credentials] = None
    try:
        if TOKEN_FILE.exists():
            creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), target_scopes)
        else:
            cfg = get_plugin_config("google_oauth") or {}
            client_id = str(cfg.get("client_id", "")).strip()
            client_secret = str(cfg.get("client_secret", "")).strip()
            refresh_token = str(cfg.get("refresh_token", "")).strip()
            if client_id and client_secret and refresh_token:
                creds = Credentials(
                    token=None,
                    refresh_token=refresh_token,
                    token_uri="https://oauth2.googleapis.com/token",
                    client_id=client_id,
                    client_secret=client_secret,
                    scopes=target_scopes,
                )

        if creds is None:
            return None, (
                "Google OAuth credentials not found. "
                "Run 'python tools/google_auth.py' to authorize."
            )

        if not creds.valid:
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                if TOKEN_FILE.exists():
                    TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")
            else:
                return None, (
                    "Google OAuth token is invalid or expired without a refresh token. "
                    "Run 'python tools/google_auth.py' to re-authorize."
                )

        return creds, None
    except Exception as exc:
        safe_err = redact_secret(str(exc))
        logger.warning("Failed to load Google credentials: %s", safe_err)
        return None, f"Failed to load Google credentials: {safe_err}"


def build_google_service(
    api_name: str,
    version: str,
    scopes: Optional[list[str]] = None,
) -> Tuple[Optional[Any], Optional[str]]:
    """Build a Google API client service for the given API name and version."""
    creds, err = get_google_credentials(scopes=scopes)
    if err or creds is None:
        return None, err or "Missing Google credentials."
    try:
        service = build(api_name, version, credentials=creds, cache_discovery=False)
        return service, None
    except Exception as exc:
        safe_err = redact_secret(str(exc))
        logger.warning("Failed to build Google %s service: %s", api_name, safe_err)
        return None, f"Failed to initialize Google {api_name} service: {safe_err}"
