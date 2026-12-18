"""Fake/scripted provider: returns a fixed canned reply, no LLM needed.

Useful for testing the agent loop and dry runs without an API key.
"""

from __future__ import annotations

from collections.abc import Sequence

from .base import Frame, Message, Provider, StreamTiming


class FakeProvider(Provider):
    name: str
    supports_images = False
    supports_audio_in = False

    def __init__(self, model: str, config) -> None:
        self.model = model
        self._config = config
        self.timing = StreamTiming()
        # "openrouter:..." style spec carries a canned reply after the colon.
        self._reply = model or 'done "task complete (fake)"'

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[object] = (),
        max_tokens: int = 800,
    ):
        self.timing = StreamTiming()
        self.timing.mark_headers()
        self.timing.mark_token()
        # Yield the canned reply in small chunks, preserving newlines so the
        # parser can split on them. Simulates a streaming LLM.
        reply = self._reply or 'done "task complete (fake)"'
        i = 0
        while i < len(reply):
            # Yield up to 8 chars at a time, but never split inside a newline.
            end = min(i + 8, len(reply))
            chunk = reply[i:end]
            if "\n" in chunk:
                # Yield up to and including the newline.
                nl = chunk.index("\n")
                chunk = reply[i : i + nl + 1]
                end = i + nl + 1
            yield chunk
            self.timing.mark_token()
            i = end
        self.timing.mark_done()


def create(model: str, config) -> Provider:
    return FakeProvider(model, config)
