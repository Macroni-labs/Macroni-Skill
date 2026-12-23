"""LLM provider adapters for Macroni.

Each provider streams plain text deltas. The agent parses complete command
lines out of that text while the model is still writing.

Module convention: expose ``create(model: str, config) -> Provider`` where
``config`` is a :class:`macroni.config.Config`. Use
``config.api_key(vendor)`` and ``config.base_url(vendor)`` instead of reading
env vars directly.
"""

from __future__ import annotations

from .base import Frame, Message, Provider, ProviderError, StreamTiming

__all__ = ["Frame", "Message", "Provider", "ProviderError", "StreamTiming"]

_PROVIDERS: dict[str, str] = {}


def register(vendor: str, dotted: str) -> None:
    """Register a provider create callable by vendor name (lazy import)."""
    _PROVIDERS[vendor] = dotted


def create(spec: str, config) -> Provider:
    """Build a provider from a ``vendor:model`` spec.

    ``vendor`` is one of ``openai``, ``anthropic``, ``gemini``, ``ollama``,
    ``openai-compatible``, ``openrouter`` or ``fake``. Returns a :class:`Provider`.
    """
    vendor, sep, model = spec.partition(":")
    vendor = vendor.strip().lower()
    model = model.strip()
    if not sep:
        raise ValueError(f"provider spec needs vendor:model, got {spec!r}")
    if vendor not in _PROVIDERS:
        _load(vendor)
    if vendor not in _PROVIDERS:
        raise ValueError(f"unknown provider vendor {vendor!r}")
    module = __import__(_PROVIDERS[vendor], fromlist=["create"])
    if vendor in {"openrouter", "openai-compatible"}:
        return module.create(model, config, vendor=vendor)
    return module.create(model, config)


def _load(vendor: str) -> None:
    """Import a provider module lazily so unused vendors add no import cost."""
    mapping = {
        "openai": "macroni.providers.openai",
        "anthropic": "macroni.providers.anthropic",
        "gemini": "macroni.providers.gemini",
        "ollama": "macroni.providers.ollama",
        "openai-compatible": "macroni.providers.openai_compatible",
        "openrouter": "macroni.providers.openai_compatible",
        "fake": "macroni.providers.fake",
    }
    dotted = mapping.get(vendor)
    if dotted:
        _PROVIDERS[vendor] = dotted


# Eager-register the always-available ones so `create` can import them.
for _v, _d in {
    "openai": "macroni.providers.openai",
    "anthropic": "macroni.providers.anthropic",
    "gemini": "macroni.providers.gemini",
    "ollama": "macroni.providers.ollama",
    "openai-compatible": "macroni.providers.openai_compatible",
    "openrouter": "macroni.providers.openai_compatible",
    "fake": "macroni.providers.fake",
}.items():
    _PROVIDERS[_v] = _d

create_provider = create

