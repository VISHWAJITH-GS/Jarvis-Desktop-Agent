"""Test fakes for LLMClient and VisionService (no network, no API key)."""

from __future__ import annotations

from typing import Any, Optional

from core.domain.llm import ImageInput


class FakeLLMClient:
    def __init__(self, text_reply: Optional[str] = "ok", json_reply: Optional[dict[str, Any]] = None):
        self.text_reply = text_reply
        self.json_reply = json_reply if json_reply is not None else {"ok": True}
        self.calls: list[tuple[str, str, str, float]] = []

    def generate_text(self, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> Optional[str]:
        self.calls.append(("text", prompt, tier, timeout_s))
        return self.text_reply

    def generate_json(self, prompt: str, *, tier: str = "default", timeout_s: float = 30.0) -> Optional[dict[str, Any]]:
        self.calls.append(("json", prompt, tier, timeout_s))
        return self.json_reply


class FakeVisionService:
    def __init__(self, reply: Optional[str] = "verified"):
        self.reply = reply
        self.calls: list[tuple[str, ImageInput, str, str, float]] = []

    def describe(self, image: ImageInput, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> Optional[str]:
        self.calls.append(("describe", image, prompt, tier, timeout_s))
        return self.reply

    def verify(self, image: ImageInput, prompt: str, *, tier: str = "fast", timeout_s: float = 30.0) -> Optional[str]:
        self.calls.append(("verify", image, prompt, tier, timeout_s))
        return self.reply
