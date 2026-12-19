"""Provider contract shared by every model adapter.

A provider streams plain text. The agent parses complete command lines out of
that text while the model is still writing, so adapters must yield text deltas
as soon as they arrive and never buffer the whole reply.

Adapter conventions:

- Module exposes ``create(model: str, config) -> Provider``. ``config`` is a
  :class:`macroni.config.Config`; use ``config.api_key(vendor)`` and
  ``config.base_url(vendor)`` instead of reading env vars directly.
- Set ``self.timing`` (a :class:`StreamTiming`) at the start of every
  ``stream()`` call so the agent can split transport time from inference time.
- Use httpx directly. No vendor SDKs.
- Never log or raise with the API key in the message.
"""

from __future__ import annotations

import time
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@runtime_checkable
class Frame(Protocol):
    """A screenshot frame handed to a vision-capable provider."""

    width: int
    height: int
    jpeg: bytes  # JPEG-encoded bytes of the frame


@dataclass(frozen=True)
class Message:
    """One chat message."""

    role: str  # "system" | "user" | "assistant"
    text: str


@dataclass
class StreamTiming:
    """Wall-clock marks (time.monotonic seconds) for one streamed request."""

    request_start: float = field(default_factory=time.monotonic)
    headers_at: float | None = None  # response headers received (transport done)
    first_token_at: float | None = None  # first non-empty text delta
    done_at: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    def mark_headers(self) -> None:
        if self.headers_at is None:
            self.headers_at = time.monotonic()

    def mark_token(self) -> None:
        if self.first_token_at is None:
            self.first_token_at = time.monotonic()

    def mark_done(self) -> None:
        self.done_at = time.monotonic()


class ProviderError(RuntimeError):
    """Raised for HTTP or protocol errors. The message is scrubbed of
    configured keys as a backstop; adapters should still never put a key in
    it."""

    def __init__(self, *args: object) -> None:
        try:
            from ..redact import redact
        except Exception:  # pragma: no cover - redact may not exist yet

            def redact(a: object) -> object:
                return a

        super().__init__(*(redact(a) if isinstance(a, str) else a for a in args))


@runtime_checkable
class Provider(Protocol):
    name: str  # "openai:gpt-5-mini"
    supports_images: bool = False
    supports_audio_in: bool = False

    def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[object] = (),
        max_tokens: int = 800,
    ) -> AsyncIterator[str]:
        """Yield text deltas. Implemented as ``async def ... yield``."""
        ...
