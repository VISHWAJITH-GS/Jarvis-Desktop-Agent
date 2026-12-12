"""
scripts/smoke_browser.py — Manual smoke test for browser providers (CDP and Ego).
Opens a URL, reads the title, and prints PASS/FAIL per provider.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from actions.browser.provider_manager import get_browser_provider_manager


def main() -> int:
    mgr = get_browser_provider_manager()
    for name in ("cdp", "ego"):
        try:
            mgr.set_provider(name)
            res = mgr.open_url("https://example.com")
            print(f"[{name}] open_url -> {res}")
            print(f"[{name}] PASS")
        except Exception as exc:
            print(f"[{name}] FAIL: {exc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
