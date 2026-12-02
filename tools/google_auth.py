"""One-time Google OAuth2 consent script for JARVIS (read-only scopes).

Run from the project root:
    python tools/google_auth.py

Reads `credentials.json` from the project root, opens a local browser consent
flow, saves `token.json`, and stores client_id, client_secret, and
refresh_token in `config/api_keys.json` via `memory.config_manager`.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from google_auth_oauthlib.flow import InstalledAppFlow

from memory.config_manager import redact_secret, save_plugin_config

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
]

CREDENTIALS_FILE = BASE_DIR / "credentials.json"
TOKEN_FILE = BASE_DIR / "token.json"


def main() -> int:
    if not CREDENTIALS_FILE.exists():
        print(f"Error: {CREDENTIALS_FILE} not found.")
        return 1

    try:
        flow = InstalledAppFlow.from_client_secrets_file(str(CREDENTIALS_FILE), SCOPES)
        creds = flow.run_local_server(port=0)

        TOKEN_FILE.write_text(creds.to_json(), encoding="utf-8")

        raw_creds = json.loads(CREDENTIALS_FILE.read_text(encoding="utf-8"))
        client_info = raw_creds.get("installed") or raw_creds.get("web") or {}
        save_plugin_config(
            "google_oauth",
            {
                "client_id": creds.client_id or client_info.get("client_id", ""),
                "client_secret": creds.client_secret or client_info.get("client_secret", ""),
                "refresh_token": creds.refresh_token or "",
            },
        )
        print("Google OAuth authorization succeeded. token.json and config/api_keys.json updated.")
        return 0
    except Exception as exc:
        print(f"Google OAuth authorization failed: {redact_secret(str(exc))}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
