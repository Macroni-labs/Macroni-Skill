"""Typed configuration from TOML + environment + CLI overrides.

Lookup order (later wins): defaults, ~/.config/macroni/config.toml,
environment (MACRONI_*), CLI flags. API keys are never stored in config;
config only names the environment variable that holds each key.
"""

from __future__ import annotations

import os
import warnings
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

try:
    import tomllib  # Python 3.11+
except ModuleNotFoundError:  # pragma: no cover - Python < 3.11
    import tomli as tomllib  # type: ignore[no-redef]

DEFAULT_KEY_ENVS: dict[str, list[str]] = {
    "openai": ["OPENAI_API_KEY"],
    "anthropic": ["ANTHROPIC_API_KEY", "CLAUDE_API_KEY"],
    "gemini": ["GEMINI_API_KEY", "GOOGLE_API_KEY"],
    "openrouter": ["OPENROUTER_API_KEY"],
    "deepseek": ["DEEPSEEK_API_KEY"],
    "openai-compatible": ["OPENAI_COMPATIBLE_API_KEY"],
}

DEFAULT_BASE_URLS: dict[str, str] = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "openrouter": "https://openrouter.ai/api/v1",
    "deepseek": "https://api.deepseek.com",
    "ollama": "http://localhost:11434/v1",
    "lmstudio": "http://localhost:1234/v1",
    "vllm": "http://localhost:8000/v1",
    "openai-compatible": "http://localhost:8000/v1",
}

CONFIG_PATHS = [
    Path.home() / ".config" / "macroni" / "config.toml",
]


@dataclass
class Config:
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    dry_run: bool = True

    # capture
    max_edge: int = 1280
    fps: float = 4.0
    jpeg_quality: int = 70

    # brain
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600

    # safety
    risk_threshold: float = 0.6
    confirmations: bool = True
    preview: bool = False

    # observability
    log_level: str = "INFO"
    metrics_enabled: bool = True
    tracing_enabled: bool = True

    # storage
    runs_dir: str = "runs"
    data_dir: str = str(Path.home() / ".macroni")

    key_envs: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_KEY_ENVS.items()}
    )
    base_urls: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BASE_URLS))

    def api_key(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            value = os.environ.get(name)
            if value:
                return value
        return None

    def api_key_source(self, vendor: str) -> str | None:
        for name in self.key_envs.get(vendor, []):
            if os.environ.get(name):
                return name
        return None

    def base_url(self, vendor: str) -> str:
        env = os.environ.get(f"MACRONI_{vendor.upper().replace('-', '_')}_BASE_URL")
        url = (env or self.base_urls.get(vendor) or "").rstrip("/")
        return url

    def public_dict(self) -> dict[str, Any]:
        return {f.name: getattr(self, f.name) for f in fields(self)}


def _coerce(current: Any, raw: str) -> Any:
    if isinstance(current, bool):
        return raw.lower() in {"1", "true", "yes", "on"}
    if isinstance(current, int):
        return int(raw)
    if isinstance(current, float):
        return float(raw)
    if isinstance(current, list):
        return [p for p in raw.split(",") if p]
    return raw


def load_config(path: str | Path | None = None, overrides: dict[str, Any] | None = None) -> Config:
    cfg = Config()
    paths = [Path(path).expanduser()] if path is not None else CONFIG_PATHS
    for p in paths:
        if path is None and not p.is_file():
            continue
        try:
            with p.open("rb") as fh:
                data = tomllib.load(fh)
        except (OSError, ValueError) as exc:
            detail = exc.strerror if isinstance(exc, OSError) else str(exc)
            raise ConfigError(f"cannot read config {p}: {detail}") from exc
        _apply(cfg, data)
    for f in fields(cfg):
        raw = os.environ.get(f"MACRONI_{f.name.upper()}")
        if raw is not None and not isinstance(getattr(cfg, f.name), dict):
            setattr(cfg, f.name, _coerce(getattr(cfg, f.name), raw))
    if overrides:
        _apply(cfg, {k: v for k, v in overrides.items() if v is not None})
    return cfg


def _apply(cfg: Config, data: dict[str, Any]) -> None:
    names = {f.name for f in fields(cfg)}
    for key, value in data.items():
        key = key.replace("-", "_")
        if key == "keys" and isinstance(value, dict):
            for vendor, env_name in value.items():
                cfg.key_envs.setdefault(vendor, []).insert(0, str(env_name))
        elif key == "base_urls" and isinstance(value, dict):
            cfg.base_urls.update({k: str(v) for k, v in value.items()})
        elif key in names:
            setattr(cfg, key, value)
        else:
            warnings.warn(
                f"unknown Macroni config key {key!r}; ignoring it",
                UserWarning,
                stacklevel=2,
            )


class ConfigError(ValueError):
    """A config file could not be opened or parsed."""


def split_spec(spec: str) -> tuple[str, str]:
    """'openrouter:google/gemini-2.5-flash' -> ('openrouter', 'google/gemini-2.5-flash')."""
    vendor, sep, rest = spec.partition(":")
    if not sep:
        return vendor.strip().lower(), ""
    return vendor.strip().lower(), rest.strip()
