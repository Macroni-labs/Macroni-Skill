"""OpenAI provider: chat completions API with optional image input."""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from typing import Any

try:
    import httpx
except ImportError as exc:  # pragma: no cover - httpx is a transitive mcp dep
    raise ImportError("httpx is required for the openai provider") from exc

from .base import Frame, Message, Provider, ProviderError, StreamTiming

LOGGER = logging.getLogger(__name__)


class OpenAIProvider(Provider):
    name: str
    supports_images = True
    supports_audio_in = False

    def __init__(self, model: str, config) -> None:
        self.model = model
        self._config = config
        self._base_url = config.base_url("openai").rstrip("/")
        self._api_key = config.api_key("openai")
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
        url = f"{self._base_url}/chat/completions"
        headers = {
            "Content-Type": "application/json",
        }
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        # Attach images to the last user message, if any.
        user_indices = [i for i, message in enumerate(messages) if message.role == "user"]
        if images and user_indices:
            last_user = user_indices[-1]
            content: list[dict[str, Any]] = []
            for i, m in enumerate(messages):
                if i == last_user:
                    parts: list[dict[str, Any]] = [{"type": "text", "text": m.text}]
                    for img in images:
                        parts.append(
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{_b64(img.jpeg)}",
                                    "detail": "low",
                                },
                            }
                        )
                    content.append({"role": m.role, "content": parts})
                else:
                    content.append({"role": m.role, "content": m.text})
            payload_messages = content
        else:
            payload_messages = [{"role": m.role, "content": m.text} for m in messages]
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": payload_messages,
            "stream": True,
            "max_tokens": max_tokens,
            "temperature": 0,
        }
        try:
            async with httpx.AsyncClient(timeout=60.0) as client:
                async with client.stream("POST", url, headers=headers, json=payload) as response:
                    if response.status_code >= 400:
                        body = await response.aread()
                        raise ProviderError(
                            f"OpenAI API error {response.status_code}: {body[:200]!r}"
                        )
                    self.timing.mark_headers()
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        data = line[len("data:") :].strip()
                        if data == "[DONE]":
                            break
                        try:
                            chunk = json.loads(data)
                        except json.JSONDecodeError as exc:
                            LOGGER.debug("Skipping malformed OpenAI SSE chunk: %s", exc)
                            continue
                        choices = chunk.get("choices") or []
                        if not choices:
                            continue
                        delta = choices[0].get("delta") or {}
                        text = delta.get("content")
                        if text:
                            self.timing.mark_token()
                            yield text
        except httpx.HTTPError as exc:
            raise ProviderError(f"OpenAI request failed: {type(exc).__name__}") from exc
        finally:
            self.timing.mark_done()


def _b64(data: bytes) -> str:
    import base64

    return base64.b64encode(data).decode()


def create(model: str, config) -> Provider:
    return OpenAIProvider(model, config)
