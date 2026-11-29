"""Pure Python LLM and Vision service interfaces (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional, Protocol


@dataclass(frozen=True)
class ImageInput:
    """Raw image bytes with MIME type, independent of any SDK."""

    data: bytes
    mime_type: str = "image/png"


@dataclass(frozen=True)
class LLMRequest:
    """Provider-agnostic text/JSON/vision generation request."""

    prompt: str
    tier: str = "fast"  # "fast" | "default" | "smart"
    timeout_s: float = 30.0
    system_instruction: Optional[str] = None
    images: tuple[ImageInput, ...] = ()
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class LLMResponse:
    """Provider-agnostic generation response."""

    text: str
    model_used: Optional[str] = None
    data: Optional[dict[str, Any]] = None
    error: Optional[str] = None


class LLMClient(Protocol):
    """Protocol for text and structured JSON generation."""

    def generate_text(self, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> Optional[str]: ...

    def generate_json(
        self, prompt: str, *, tier: str = "default", timeout_s: float = 30.0
    ) -> Optional[dict[str, Any]]: ...


class VisionService(Protocol):
    """Protocol for image description and visual verification."""

    def describe(
        self, image: ImageInput, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0
    ) -> Optional[str]: ...

    def verify(
        self, image: ImageInput, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0
    ) -> Optional[str]: ...
