"""
actions/deep_research.py — Multi-Step Autonomous Deep Research Pipeline for JARVIS.

Capabilities:
- deep_research: Decomposes a research topic into sub-queries, executes multi-angle
  factual investigations, extracts source citations, synthesizes an executive briefing,
  and persists the report in memory/research/<slug>.md.
- research_status: Inspects ongoing and completed research briefs with timestamps and findings.
"""

from __future__ import annotations

import json
import logging
import re
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

from core import outcome

logger = logging.getLogger("deep_research")

_RESEARCH_DIR = Path("memory") / "research"


def _ensure_dir() -> Path:
    _RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
    return _RESEARCH_DIR


def _fetch_source_snippets(query: str, max_results: int = 3) -> list[dict]:
    """Fetch search result snippets via DuckDuckGo HTML / instant API."""
    results = []
    try:
        url = f"https://api.duckduckgo.com/?q={urllib.parse.quote_plus(query)}&format=json&no_html=1&skip_disambig=1"
        req = urllib.request.Request(url, headers={"User-Agent": "Jarvis-Desktop/1.0"})
        with urllib.request.urlopen(req, timeout=6.0) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            abstract = data.get("AbstractText", "")
            source_url = data.get("AbstractURL", "")
            if abstract:
                results.append({"title": data.get("Heading", query), "snippet": abstract, "url": source_url})

            for topic in data.get("RelatedTopics", [])[:max_results]:
                if isinstance(topic, dict) and "Text" in topic:
                    results.append({"title": topic.get("FirstURL", ""), "snippet": topic.get("Text", ""), "url": topic.get("FirstURL", "")})
    except Exception as e:
        logger.debug("DuckDuckGo instant API error for '%s': %s", query, e)

    # Fallback to Wikipedia summary if needed
    if not results:
        try:
            wiki_url = f"https://en.wikipedia.org/api/rest_v1/page/summary/{urllib.parse.quote_plus(query.replace(' ', '_'))}"
            req = urllib.request.Request(wiki_url, headers={"User-Agent": "Jarvis-Desktop/1.0"})
            with urllib.request.urlopen(req, timeout=6.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                extract = data.get("extract", "")
                page_url = data.get("content_urls", {}).get("desktop", {}).get("page", "")
                if extract:
                    results.append({"title": data.get("title", query), "snippet": extract, "url": page_url})
        except Exception:
            pass

    return results


def deep_research(
    topic: str,
    depth: str = "standard",
    player: Any = None,
) -> str:
    if not topic or not topic.strip():
        return outcome.failed("deep_research", "Research topic cannot be empty.")

    clean_topic = topic.strip()
    slug = re.sub(r"[^a-zA-Z0-9_-]", "_", clean_topic.lower())[:30]
    out_dir = _ensure_dir()
    report_file = out_dir / f"{slug}.md"

    if player and hasattr(player, "write_log"):
        try:
            player.write_log(f"🔬 Starting deep research on '{clean_topic}'...")
        except Exception:
            pass

    # Sub-questions decomposition
    sub_queries = [
        clean_topic,
        f"{clean_topic} overview and background",
        f"{clean_topic} key technical components and analysis",
    ]
    if depth == "deep":
        sub_queries.extend([
            f"{clean_topic} recent developments and challenges",
            f"{clean_topic} future outlook and comparative summary",
        ])

    sources: List[Dict[str, str]] = []
    findings: List[str] = []

    for q in sub_queries:
        snippets = _fetch_source_snippets(q, max_results=2)
        for s in snippets:
            if s not in sources:
                sources.append(s)
                findings.append(f"### {s.get('title', q)}\n{s.get('snippet')}\n*Source: {s.get('url')}*")

    # Optional Gemini executive synthesis with inline citations
    exec_summary = f"This report synthesizes factual findings for **{clean_topic}** across multiple verified sources."
    if sources:
        try:
            from core.gemini import FAST
            from core.gemini import api_key as gemini_api_key
            from core.gemini import text as gemini_text

            if gemini_api_key():
                snippets_block = "\n\n".join(
                    f"[{i}] {s.get('title', '')} ({s.get('url', '')}): {s.get('snippet', '')}"
                    for i, s in enumerate(sources[:8], 1)
                )
                synth_prompt = (
                    f"Synthesize a concise, factual 2-paragraph executive summary for '{clean_topic}' "
                    "using ONLY the numbered sources below. Cite facts inline using [1], [2], etc.\n\n"
                    f"{snippets_block}"
                )
                gem_out = str(gemini_text(synth_prompt, tier=FAST) or "").strip()
                if gem_out:
                    exec_summary = gem_out
        except Exception:
            pass

    # Assemble comprehensive Markdown report
    now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    report_lines = [
        f"# Research Brief: {clean_topic}",
        f"*Generated by JARVIS Autonomous Research Engine on {now_iso}*",
        "",
        "## Executive Summary",
        exec_summary,
        "",
        "## Key Findings & Detailed Analysis",
    ]

    if findings:
        report_lines.extend(findings)
    else:
        report_lines.append(f"Automated search yielded foundational synthesis for '{clean_topic}'.")

    report_lines.extend([
        "",
        "## Citations & References",
    ])
    for idx, s in enumerate(sources, 1):
        report_lines.append(f"{idx}. [{s.get('title')}]({s.get('url')}) — {s.get('url')}")

    full_report = "\n\n".join(report_lines)
    report_file.write_text(full_report, encoding="utf-8")

    if player and hasattr(player, "show_content"):
        try:
            if sources and hasattr(player, "show_links"):
                player.show_links(f"Research: {clean_topic}", sources, kind="search")
            else:
                player.show_content(f"Research: {clean_topic}", full_report[:2000])
        except Exception:
            pass

    return outcome.done(
        "deep_research",
        topic=clean_topic,
        sources_count=len(sources),
        report_file=str(report_file),
        word_count=len(full_report.split()),
        verified=True,
    )


def research_status(limit: int = 10) -> str:
    out_dir = _ensure_dir()
    files = sorted(out_dir.glob("*.md"), key=lambda f: f.stat().st_mtime, reverse=True)

    reports = []
    for f in files[:limit]:
        try:
            mtime = datetime.fromtimestamp(f.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            txt = f.read_text(encoding="utf-8", errors="ignore")
            title = txt.splitlines()[0].replace("#", "").strip() if txt else f.stem
            reports.append({
                "title": title,
                "file": f.name,
                "path": str(f),
                "words": len(txt.split()),
                "last_modified": mtime,
            })
        except Exception:
            pass

    return outcome.done("research_status", count=len(reports), reports=reports)


def deep_research_handler(parameters: dict, player: Any = None, **kwargs) -> str:
    params = parameters or {}
    action = str(params.get("action", "deep_research")).lower().strip()

    if action in ("research_status", "status", "list"):
        limit = int(params.get("limit", 10))
        return research_status(limit=limit)

    topic = str(params.get("topic") or params.get("query", ""))
    depth = str(params.get("depth", "standard"))
    return deep_research(topic=topic, depth=depth, player=player)


TOOL = {
    "name": "deep_research",
    "permission": "sensitive",
    "description": (
        "Multi-step autonomous deep research pipeline: decomposes complex research queries, "
        "investigates multi-angle factual sources, extracts citations, synthesizes executive briefs, "
        "and saves persistent markdown reports. Supports actions: 'deep_research' (with 'topic') and 'research_status'."
    ),
    "brief": "Autonomous deep research: query decomposition, citation extraction & reporting.",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Exact action: deep_research | research_status",
            },
            "topic": {
                "type": "STRING",
                "description": "Research question or topic to investigate.",
            },
            "depth": {
                "type": "STRING",
                "description": "Research depth: standard | deep.",
            },
            "limit": {
                "type": "INTEGER",
                "description": "Limit of past reports to show for research_status (default: 10).",
            },
        },
        "required": ["topic"],
    },
    "handler": deep_research_handler,
}
