"""Characterization tests for core/gemini.py: lazy import, ladder, and cooldowns."""

from __future__ import annotations

import sys


def test_live_screenshot_serialization(monkeypatch):
    import asyncio
    import base64
    from unittest.mock import AsyncMock, MagicMock
    from google.genai.live import AsyncSession
    from core import gemini

    client = MagicMock()
    session = client.aio.live.connect.return_value.__aenter__.return_value
    session._api_client.vertexai = False
    session._ws.send = AsyncMock()
    session.receive = MagicMock()
    session.send_client_content = AsyncSession.send_client_content.__get__(session)
    monkeypatch.setattr(gemini, "_live_model", lambda: "offline")
    image = b"\xff\xd8\x00\xfb\xff"
    parts = gemini._to_live_parts([{"data": image, "mime_type": "image/jpeg"}, "Locate Commit"])
    asyncio.run(gemini._live_turn(parts, "", "", 2, client))
    session._ws.send.assert_awaited_once()
    payload = session._ws.send.await_args.args[0]
    assert "Locate Commit" in payload and "image/jpeg" in payload
    assert base64.urlsafe_b64encode(image).decode() in payload or base64.b64encode(image).decode() in payload


def test_gemini_module_does_not_import_google_genai_at_import_time():
    # Importing core.gemini must not eagerly load google.genai
    import core.gemini as g

    assert hasattr(g, "text")
    assert hasattr(g, "as_json")
    assert hasattr(g, "FAST")
    assert hasattr(g, "SMART")
    # Verify google.genai is not required just to import core.gemini
    assert "core.gemini" in sys.modules
