"""Ratchet test for legacy raw str/dict returns in actions/ and plugins/."""

from __future__ import annotations

import os
from pathlib import Path

from core.domain.result import ActionResult, normalize_legacy_return

ALLOWLIST_PATH = Path(__file__).resolve().parent / "legacy_return_allowlist.txt"


def test_normalize_legacy_return_never_infers_done():
    res, is_legacy = normalize_legacy_return("Opened WhatsApp.", "open_app")
    assert is_legacy is True
    assert isinstance(res, ActionResult)
    assert res.status == "unverified"
    assert res.verified is False
    assert res.success is False

    ar = ActionResult.done("open_app", "Opened WhatsApp.")
    res2, is_legacy2 = normalize_legacy_return(ar, "open_app")
    assert is_legacy2 is False
    assert res2 is ar


def test_legacy_raw_only_ratchet_allowlist():
    """Fail if any file outside the allowlist returns raw, or if a listed file is migrated."""
    allowlist = {
        line.strip()
        for line in ALLOWLIST_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    }
    actual_raw_only: set[str] = set()
    for folder in ("actions", "plugins"):
        for f in sorted(os.listdir(folder)):
            if not f.endswith(".py") or f.startswith("_"):
                continue
            p = f"{folder}/{f}"
            src = open(p, encoding="utf-8", errors="ignore").read()
            if "ActionResult" not in src and "outcome." not in src:
                actual_raw_only.add(p)

    added = actual_raw_only - allowlist
    migrated = allowlist - actual_raw_only
    assert not added, f"New raw-only handlers added (must return ActionResult): {sorted(added)}"
    assert not migrated, f"Migrated handlers still in allowlist (remove them): {sorted(migrated)}"
