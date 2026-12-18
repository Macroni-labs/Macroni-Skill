"""Gemini provider: Gemini API with inline image input."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

try:
    import httpx
except ImportError as exc:  # pragma: no cover - httpx is a transitive mcp dep
    raise ImportError("httpx is required for the gemini provider") from exc

from .base import Frame, Message, Provider, ProviderError, StreamTiming

LOGGER = logging.getLogger(__name__)


class GeminiProvider(Provider):
    name: str
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, config) -> None:
        self.model = model
        self._config = config
        self._base_url = config.base_url("gemini").rstrip("/")
        self._api_key = config.api_key("gemini")
        self.timing = StreamTiming()

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[object] = (),
        max_tokens: int = 800,
    ):
        self.timing = StreamTiming()
        # Gemini passes the key as a query parameter.
        url = (
            f"{self._base_url}/models/{self.model}:streamGenerateContent?key={self._api_key or ''}"
        )
        headers = {"Content-Type": "application/json"}
        contents: list[dict[str, Any]] = []
        for m in messages:
            role = "user" if m.role in ("user", "system") else "model"
            parts: list[dict[str, Any]] = [{"text": m.text}]
            contents.append({"role": role, "parts": parts})
        # Attach images to the first user turn.
        if images:
            for img in images:
                contents[0]["parts"].append(
                    {
                        "inlineData": {
                            "mimeType": "image/jpeg",
                            "data": _b64(img.jpeg),
                        }
                    }
                )
        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": {
                "temperature": 0,
                "maxOutputTokens": max_tokens,
            },
        }
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        raise ProviderError(
                            f"Gemini API error {response.status_code}: {body[:200]!r}"
                        )
                    self.timing.mark_headers()
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError as exc:
                            LOGGER.debug("Skipping malformed Gemini stream event: %s", exc)
                            continue
                        candidates = chunk.get("candidates") or []
                        if not candidates:
                            continue
                        parts = candidates[0].get("content", {}).get("parts") or []
                        for part in parts:
                            text = part.get("text")
                            if text:
                                self.timing.mark_token()
                                yield text
        except httpx.HTTPError as exc:
            raise ProviderError(f"Gemini request failed: {type(exc).__name__}") from exc
        finally:
            self.timing.mark_done()


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode()


def create(model: str, config) -> Provider:
    return GeminiProvider(model, config)
