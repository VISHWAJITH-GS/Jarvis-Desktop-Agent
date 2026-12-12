"""core/genui — Schema-driven Generative UI (stdlib-only)."""

from core.genui.schema import SPEC_PROMPT, SpecError, render_template, response_json_schema, validate_spec
from core.genui.templates import checklist_spec, form_spec, quiz_spec

__all__ = [
    "SPEC_PROMPT",
    "SpecError",
    "checklist_spec",
    "form_spec",
    "quiz_spec",
    "render_template",
    "response_json_schema",
    "validate_spec",
]
