"""core/genui/generator.py — One-shot LLM GenUI spec generator with retry and template fallback."""

from __future__ import annotations

from typing import Any, Callable, Optional

from core.genui.schema import SPEC_PROMPT, SpecError, validate_spec
from core.genui.templates import checklist_spec, form_spec, quiz_spec


class GenerationFailed(RuntimeError):
    """Raised when both LLM generation and template fallback fail."""


def _fallback_template(request: str) -> Optional[dict[str, Any]]:
    low = request.lower()
    if "quiz" in low:
        return quiz_spec(
            [{"question": "Sample Question", "options": ["Option A", "Option B"], "answer": "Option A"}],
            title="Quick Quiz",
        )
    if "checklist" in low or "todo" in low:
        return checklist_spec(["Item 1", "Item 2", "Item 3"], title="Checklist")
    if "form" in low:
        return form_spec([{"key": "name", "label": "Name"}], title="Form")
    return None


def generate_spec(
    request: str,
    *,
    retries: int = 1,
    llm_fn: Optional[Callable[[str], Optional[str]]] = None,
) -> dict[str, Any]:
    """Generate and validate a GenUI spec from a user request."""
    req = str(request or "").strip()[:1000]
    if llm_fn is None:
        from core import gemini

        def _call(p: str) -> Optional[str]:
            return gemini.text(p, tier=gemini.SMART)

        llm_fn = _call

    prompt = f"{SPEC_PROMPT}\n\n[USER_REQUEST]\n{req}\n[/USER_REQUEST]"
    last_err: Optional[Exception] = None

    for attempt in range(retries + 1):
        raw = llm_fn(prompt)
        if not raw:
            last_err = SpecError("Empty response from model")
        else:
            try:
                return validate_spec(raw)
            except SpecError as exc:
                last_err = exc
                prompt = (
                    f"{SPEC_PROMPT}\n\nYour previous output was invalid: {exc}. "
                    f"Output a corrected JSON object only.\n\n[USER_REQUEST]\n{req}\n[/USER_REQUEST]"
                )

    fb = _fallback_template(req)
    if fb is not None:
        return validate_spec(fb)

    raise GenerationFailed(f"GenUI generation failed: {last_err}")
