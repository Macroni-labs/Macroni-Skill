"""Ollama provider: local chat API with optional image input."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

try:
    import httpx
except ImportError as exc:  # pragma: no cover - httpx is a transitive mcp dep
    raise ImportError("httpx is required for the ollama provider") from exc

from .base import Frame, Message, Provider, ProviderError, StreamTiming

LOGGER = logging.getLogger(__name__)


class OllamaProvider(Provider):
    name: str
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, config) -> None:
        self.model = model
        self._config = config
        self._base_url = config.base_url("ollama").rstrip("/")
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
        url = f"{self._base_url}/api/chat"
        messages_payload: list[dict[str, Any]] = []
        for m in messages:
            entry: dict[str, Any] = {"role": m.role, "content": m.text}
            messages_payload.append(entry)
        # Attach images to the last user message.
        if images:
            for m in reversed(messages_payload):
                if m["role"] == "user":
                    m["images"] = [_b64(img.jpeg) for img in images]
                    break
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages_payload,
            "stream": True,
            "options": {"temperature": 0, "num_predict": max_tokens},
        }
        try:
            async with httpx.AsyncClient(timeout=120.0) as client:
                async with client.stream("POST", url, json=payload) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        raise ProviderError(
                            f"Ollama API error {response.status_code}: {body[:200]!r}"
                        )
                    self.timing.mark_headers()
                    async for line in response.aiter_lines():
                        if not line:
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError as exc:
                            LOGGER.debug("Skipping malformed Ollama stream event: %s", exc)
                            continue
                        if chunk.get("done"):
                            break
                        msg = chunk.get("message") or {}
                        text = msg.get("content")
                        if text:
                            self.timing.mark_token()
                            yield text
        except httpx.HTTPError as exc:
            raise ProviderError(f"Ollama request failed: {type(exc).__name__}") from exc
        finally:
            self.timing.mark_done()


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode()


def create(model: str, config) -> Provider:
    return OllamaProvider(model, config)
