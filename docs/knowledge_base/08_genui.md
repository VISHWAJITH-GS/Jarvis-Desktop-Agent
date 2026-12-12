# 08 — Generative UI (GenUI)

## Overview
GenUI lets JARVIS build native PyQt6 interactive panels (quizzes, checklists, forms, calculators, charts) from a strict JSON v1 spec without ever generating HTML, JS, or Python code.

## Architecture
- `core/genui/schema.py`: Whitelist validator (`validate_spec`), limits (depth 6, 80 nodes, 32 KB), strict regex `{key}` template substitution (`render_template`), and `SPEC_PROMPT`.
- `core/genui/templates.py`: Deterministic fallback builders (`quiz_spec`, `checklist_spec`, `form_spec`).
- `core/genui/generator.py`: One-shot `generate_spec()` via `core.gemini` with retry-on-`SpecError` and template fallback.
- `core/genui/events.py`: Event sanitization, 5/10s per-window rate limiting, and untrusted-data formatting.
- `gui/genui.py` & `gui/genui_charts.py`: Native PyQt6 `GenUIWindow` renderer with `Qt.TextFormat.PlainText` enforcement and `QPainter` bar/line charts.
- `actions/generate_ui.py`: `create_interactive_display` and `update_interactive_display` tools (`tier="extra"`, `NORMAL` permission).

## How to add a component
1. Add the component's allowed props to `_NODE_PROPS` and validation branch in `core/genui/schema.py`.
2. Add a `_build_<type>(self, node)` method and register it in `GenUIWindow._build_node()` in `gui/genui.py`.
3. Add unit tests in `tests/test_genui_schema.py` and `tests/test_genui_renderer.py`.
