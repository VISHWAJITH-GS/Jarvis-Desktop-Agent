"""Shared text/code normalization helpers for browser and desktop typing tools."""

from __future__ import annotations

import re
import textwrap

_CODE_INDICATORS = (
    "#include",
    "#define",
    "import ",
    "from ",
    "def ",
    "class ",
    "int main",
    "void ",
    "public ",
    "private ",
    "protected ",
    "return ",
    "while (",
    "for (",
    "if (",
    "system.out",
    "console.log",
    "<html>",
    "<!doctype",
    "select ",
    "insert into",
    "create table",
    "function ",
    "=>",
    "{",
    "}",
    "();",
    "};",
)


def is_code_or_multiline(text: str) -> bool:
    """Return True if *text* contains newlines or recognizable code syntax."""
    if not text:
        return False
    if "\n" in text or "\r" in text:
        return True
    low = text.lower()
    return any(ind in low for ind in _CODE_INDICATORS)


def normalize_code_text(text: str) -> str:
    """Normalize line endings, strip outer markdown fences, and dedent common leading margin."""
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    stripped = raw.strip("\n")
    if stripped.lstrip().startswith("```"):
        stripped = re.sub(r"^[ \t]*```[a-zA-Z0-9_+-]*[ \t]*\n?", "", stripped)
        stripped = re.sub(r"\n?[ \t]*```[ \t]*$", "", stripped)
    dedented = textwrap.dedent(stripped)
    lines = [line.rstrip() for line in dedented.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)
