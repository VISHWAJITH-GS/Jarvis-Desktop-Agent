"""Pure-Python parser, normalizer, and content sniffer for structured display payloads."""

from __future__ import annotations

import codecs
import re
from typing import Optional

from core.domain.display import DisplayPayload, Kind, Link

_ITEM_HEADER_RE = re.compile(r"^\s*(\d+)\.\s+(.+?)\s*(?:\[([^\]]+)\])?\s*$")
_URL_START_RE = re.compile(r"^\s*https?://\S+", re.IGNORECASE)
_FENCED_BLOCK_RE = re.compile(r"```([A-Za-z0-9_+\-#.]*)\s*\n?(.*?)```", re.DOTALL)
_DATE_IN_BRACKET_RE = re.compile(
    r"^(.*?)\s*[·•|,-]\s*(\d{4}-\d{2}-\d{2}.*|\d+[hdwm]\s+ago|yesterday|today)$",
    re.IGNORECASE,
)

_BRACE_LANGUAGES = frozenset({"java", "c", "cpp", "c++", "csharp", "c#", "cs", "js", "javascript", "ts", "typescript", "go", "rust", "php", "css"})

_TITLE_LANG_MAP = [
    ("javascript", "javascript"),
    ("typescript", "typescript"),
    ("python", "python"),
    ("java", "java"),
    ("c++", "cpp"),
    ("cpp", "cpp"),
    ("c#", "csharp"),
    ("csharp", "csharp"),
    ("rust", "rust"),
    ("golang", "go"),
    ("sql", "sql"),
    ("html", "html"),
    ("css", "css"),
    ("bash", "bash"),
    ("powershell", "powershell"),
    ("json", "json"),
    ("yaml", "yaml"),
]


def normalize_text(s: str) -> str:
    """Decode literal escape sequences when text has <= 1 real newline, strip stray outer quotes, normalize CRLF/tabs."""
    if not s or not isinstance(s, str):
        return "" if s is None else str(s)

    text = s
    # Strip stray outer matching quotes if the whole string was JSON-quoted
    if len(text) >= 2 and ((text[0] == '"' and text[-1] == '"') or (text[0] == "'" and text[-1] == "'")):
        if "\\n" in text or '\\"' in text:
            text = text[1:-1]

    # Decode literal escapes only if <= 1 real newline and literal escapes are present
    if text.count("\n") <= 1 and ("\\n" in text or "\\t" in text or '\\"' in text):
        try:
            text = codecs.decode(text, "unicode_escape")
        except Exception:
            text = text.replace("\\r\\n", "\n").replace("\\n", "\n").replace("\\t", "\t").replace('\\"', '"')

    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\t", "    ")
    return text


def detect_language(code: str, title: str = "", hint: str = "") -> str:
    """Detect programming language from explicit hint, title words, keyword heuristics, or pygments."""
    if hint and hint.strip():
        return hint.strip().lower()

    t_low = f" {title.lower()} "
    for kw, lang in _TITLE_LANG_MAP:
        if f" {kw} " in t_low or t_low.strip().startswith(kw) or f"({kw})" in t_low:
            return lang

    c = code or ""
    if "public class " in c or "System.out.println" in c or "public static void main" in c:
        return "java"
    if re.search(r"^\s*def\s+\w+\s*\(", c, re.M) or re.search(r"^\s*import\s+\w+", c, re.M) and ":" in c:
        return "python"
    if "#include" in c or "std::" in c:
        return "cpp"
    if "function " in c or "const " in c and "=>" in c or "console.log" in c:
        return "javascript"
    if "fn main(" in c or "let mut " in c:
        return "rust"
    if "package main" in c and "func " in c:
        return "go"
    if re.search(r"\bSELECT\b.+\bFROM\b", c, re.I | re.S):
        return "sql"

    try:
        from pygments.lexers import guess_lexer

        lexer = guess_lexer(c)
        name = (lexer.aliases[0] if lexer.aliases else lexer.name).lower()
        if name not in ("text", "txt"):
            return name
    except Exception:
        pass
    return ""


def reflow_braces(code: str, language: str = "") -> str:
    """Re-indent collapsed single/two-line brace-language code while preserving string/char literals and for-headers."""
    if not code or not isinstance(code, str):
        return code
    lang = (language or "").lower().strip()
    if lang not in _BRACE_LANGUAGES:
        return code
    lines = [ln for ln in code.splitlines() if ln.strip()]
    if len(lines) > 2 or len(code) <= 80:
        return code

    out: list[str] = []
    buf: list[str] = []
    depth = 0
    in_str: str | None = None
    escaped = False
    paren_depth = 0
    i = 0
    n = len(code)

    def _flush_line(indent_level: int):
        s = "".join(buf).strip()
        buf.clear()
        if s:
            out.append(("    " * max(0, indent_level)) + s)

    while i < n:
        ch = code[i]
        if escaped:
            buf.append(ch)
            escaped = False
            i += 1
            continue

        if in_str is not None:
            buf.append(ch)
            if ch == "\\":
                escaped = True
            elif ch == in_str:
                in_str = None
            i += 1
            continue

        if ch in ('"', "'"):
            in_str = ch
            buf.append(ch)
            i += 1
            continue

        if ch == "(":
            paren_depth += 1
            buf.append(ch)
            i += 1
            continue
        if ch == ")":
            paren_depth = max(0, paren_depth - 1)
            buf.append(ch)
            i += 1
            continue

        if ch == "{":
            buf.append(" {")
            _flush_line(depth)
            depth += 1
            i += 1
            continue

        if ch == "}":
            _flush_line(depth)
            depth = max(0, depth - 1)
            buf.append("}")
            _flush_line(depth)
            i += 1
            continue

        if ch == ";" and paren_depth == 0:
            buf.append(";")
            _flush_line(depth)
            i += 1
            continue

        buf.append(ch)
        i += 1

    _flush_line(depth)
    return "\n".join(out) if out else code


def _looks_like_whole_code(text: str, title: str = "") -> bool:
    t_low = (title or "").lower()
    if any(w in t_low for w in ("code", "script", "program", "snippet")) or any(
        kw in t_low for kw, _ in _TITLE_LANG_MAP
    ):
        if any(tok in text for tok in ("{", "}", ";", "def ", "class ", "import ", "#include", "function ")):
            return True
    if ("{" in text and "}" in text and ";" in text) and any(
        kw in text for kw in ("public class", "function ", "int ", "void ", "return ", "const ", "let ")
    ):
        return True
    lines = [ln for ln in text.splitlines() if ln.strip()]
    if len(lines) >= 4:
        indented = sum(1 for ln in lines if ln.startswith(("    ", "\t")))
        if indented / len(lines) >= 0.75:
            return True
    return False


def extract_blocks(
    text: str,
    title: str = "",
    content_type: str | None = None,
    language: str | None = None,
) -> list[tuple]:
    """Split text into ('code', lang, body) and ('prose', text) blocks. Never raises."""
    try:
        norm = normalize_text(text)
        if not norm.strip():
            return [("prose", norm)]

        if content_type == "code":
            lang = detect_language(norm, title=title, hint=language or "")
            body = reflow_braces(norm, lang)
            return [("code", lang, body)]

        matches = list(_FENCED_BLOCK_RE.finditer(norm))
        if matches:
            blocks: list[tuple] = []
            pos = 0
            for m in matches:
                before = norm[pos : m.start()].strip()
                if before:
                    blocks.append(("prose", before))
                fence_lang = (m.group(1) or "").strip()
                code_body = m.group(2).strip("\n")
                lang = detect_language(code_body, title=title, hint=fence_lang or (language or ""))
                code_body = reflow_braces(code_body, lang)
                blocks.append(("code", lang, code_body))
                pos = m.end()
            after = norm[pos:].strip()
            if after:
                blocks.append(("prose", after))
            return blocks or [("prose", norm)]

        if _looks_like_whole_code(norm, title=title):
            lang = detect_language(norm, title=title, hint=language or "")
            body = reflow_braces(norm, lang)
            return [("code", lang, body)]

        return [("prose", norm)]
    except Exception:
        return [("prose", "" if text is None else str(text))]


def _clean_snippet(snippet_lines: list[str], title: str) -> str:
    joined = " ".join(line.strip() for line in snippet_lines if line.strip())
    if not joined:
        return ""
    norm_title = re.sub(r"\W+", "", title.lower())
    norm_snip = re.sub(r"\W+", "", joined.lower())
    if norm_title and norm_snip and (norm_snip == norm_title or norm_title.startswith(norm_snip[:40])):
        return ""
    if len(joined) > 240:
        return joined[:237].rstrip() + "..."
    return joined


def parse_search_text(text: str, title: str = "") -> Optional[DisplayPayload]:
    """Parse legacy numbered search/news text into a DisplayPayload, or return None."""
    try:
        if not text or not isinstance(text, str):
            return None

        lines = text.splitlines()
        items: list[Link] = []
        current: dict | None = None
        collecting_url = False

        def _flush():
            nonlocal current, collecting_url
            if current is None:
                return
            url = "".join(current["url_parts"]).strip()
            if url:
                items.append(
                    Link(
                        title=current["title"],
                        url=url,
                        source=current["source"],
                        snippet=_clean_snippet(current["snippet_lines"], current["title"]),
                        published=current["published"],
                    )
                )
            current = None
            collecting_url = False

        for line in lines:
            stripped = line.strip()
            m_hdr = _ITEM_HEADER_RE.match(line)
            if m_hdr:
                _flush()
                raw_title = m_hdr.group(2).strip()
                bracket = (m_hdr.group(3) or "").strip()
                source = bracket
                published = ""
                if bracket:
                    m_date = _DATE_IN_BRACKET_RE.match(bracket)
                    if m_date:
                        source = m_date.group(1).strip()
                        published = m_date.group(2).strip()
                current = {
                    "title": raw_title,
                    "source": source,
                    "published": published,
                    "snippet_lines": [],
                    "url_parts": [],
                }
                collecting_url = False
                continue

            if current is None:
                continue

            if not stripped:
                collecting_url = False
                continue

            if _URL_START_RE.match(stripped):
                current["url_parts"].append(stripped)
                collecting_url = True
                continue

            if collecting_url:
                if " " not in stripped and not _ITEM_HEADER_RE.match(line):
                    current["url_parts"].append(stripped)
                    continue
                collecting_url = False

            current["snippet_lines"].append(stripped)

        _flush()

        if len(items) < 2:
            return None

        lower_title = (title or "").lower()
        kind: Kind = "news" if any(k in lower_title for k in ("news", "tech, engineering", "headlines")) else "search"
        return DisplayPayload(kind=kind, title=title, items=items, raw=text)
    except Exception:
        return None


def sniff(
    text: str,
    title: str = "",
    content_type: str | None = None,
    language: str | None = None,
) -> DisplayPayload:
    """Classify plain text into a DisplayPayload. Never raises."""
    try:
        raw = "" if text is None else str(text)
        if content_type not in ("code", "prose"):
            parsed = parse_search_text(raw, title=title)
            if parsed is not None:
                return parsed

        blocks = extract_blocks(raw, title=title, content_type=content_type, language=language)
        if len(blocks) == 1 and blocks[0][0] == "code":
            _, lang, body = blocks[0]
            return DisplayPayload(kind="code", title=title, items=[body], language=lang, raw=body)

        return DisplayPayload(kind="text", title=title, items=blocks, raw=normalize_text(raw))
    except Exception:
        raw = "" if text is None else str(text)
        return DisplayPayload(kind="text", title=title, items=[("prose", raw)], raw=raw)
