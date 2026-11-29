"""Fail if any local file path linked from docs/ARCHITECTURE.md does not exist."""

from __future__ import annotations

import re
from pathlib import Path

_LINK_RE = re.compile(r"\[[^\]]+\]\(([^)#]+)(?:#[^)]*)?\)")


def test_architecture_md_links_exist():
    doc = Path("docs/ARCHITECTURE.md")
    text = doc.read_text(encoding="utf-8")
    missing = []
    for target in _LINK_RE.findall(text):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        p = Path(target) if target.startswith("docs/") else doc.parent / target
        if not p.exists():
            missing.append(target)
    assert not missing, f"Broken links in docs/ARCHITECTURE.md: {missing}"
