"""Anthropic provider: Messages API with optional image input."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

try:
    import httpx
except ImportError as exc:  # pragma: no cover - httpx is a transitive mcp dep
    raise ImportError("httpx is required for the anthropic provider") from exc

from .base import Frame, Message, Provider, ProviderError, StreamTiming

LOGGER = logging.getLogger(__name__)


class AnthropicProvider(Provider):
    name: str
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, config) -> None:
        self.model = model
        self._config = config
        self._base_url = config.base_url("anthropic").rstrip("/")
        self._api_key = config.api_key("anthropic")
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
        url = f"{self._base_url}/v1/messages"
        headers = {
            "Content-Type": "application/json",
            "x-api-key": self._api_key or "",
            "anthropic-version": "2023-06-01",
            "anthropic-beta": "max-tokens-3x-2025-02-06",
        }
        # Anthropic wants system messages separated from user/assistant turns.
        system = ""
        convo: list[dict[str, Any]] = []
        for m in messages:
            if m.role == "system":
                system = m.text
            else:
                content: list[dict[str, Any]] = [{"type": "text", "text": m.text}]
                if images and m.role == "user" and not convo:
                    # Attach all images to the first user turn.
                    for img in images:
                        content.append(
                            {
                                "type": "image",
                                "source": {
                                    "type": "base64",
                                    "media_type": "image/jpeg",
                                    "data": _b64(img.jpeg),
                                },
                            }
                        )
                convo.append({"role": m.role, "content": content})
        payload: dict[str, Any] = {
            "model": self.model,
            "max_tokens": max_tokens,
            "temperature": 0,
            "messages": convo,
            "stream": True,
        }
        if system:
            payload["system"] = system
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        raise ProviderError(
                            f"Anthropic API error {response.status_code}: {body[:200]!r}"
                        )
                    self.timing.mark_headers()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[len("data:") :].strip()
                        if not data:
                            continue
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError as exc:
                            LOGGER.debug("Skipping malformed Anthropic stream event: %s", exc)
                            continue
                        if chunk.get("type") == "content_block_delta":
                            delta = chunk.get("delta") or {}
                            text = delta.get("text")
                            if text:
                                self.timing.mark_token()
                                yield text
                        elif chunk.get("type") == "message_stop":
                            break
        except httpx.HTTPError as exc:
            raise ProviderError(f"Anthropic request failed: {type(exc).__name__}") from exc
        finally:
            self.timing.mark_done()


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode()


def create(model: str, config) -> Provider:
    return AnthropicProvider(model, config)
