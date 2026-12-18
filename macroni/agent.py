"""The Macroni agent: provider + capture + safety + execution, driven by a
planner loop. One object does everything a ``run`` needs.

Example::

    from macroni import Agent

    async def main():
        agent = Agent(provider="openrouter:google/gemini-3.1-flash-lite")
        result = await agent.run("open Safari and search for flights")
        print(result.status, result.summary)
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Callable, Optional

from . import commands  # noqa: F401  (ensures the grammar module is imported)
from .act.executor import Executor, ExecResult
from .brain.loop import Brain, BrainConfig, RunResult
from .capture import Capturer
from .config import Config, load_config
from .providers import create as create_provider
from .safety.gate import SafetyGate, terminal_confirm


@dataclass
class AgentOptions:
    provider: str = "openrouter:google/gemini-3.1-flash-lite"
    dry_run: bool = True
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    risk_threshold: float = 0.6
    confirmations: bool = True
    fps: float = 4.0
    max_edge: int = 1280
    jpeg_quality: int = 70


class Agent:
    """Context-managed agent. On close, releases any held input.

    Pass ``capturer`` to inject a custom frame source (e.g. a mock for
    headless testing or a pre-built Capturer). When omitted, Macroni's
    platform screen capture is used.
    """

    def __init__(
        self,
        *,
        provider: Optional[str] = None,
        config: Optional[Config] = None,
        options: Optional[AgentOptions] = None,
        confirm: Optional[Callable] = None,
        capturer: Optional[Capturer] = None,
    ) -> None:
        opts = options or AgentOptions()
        if provider is not None:
            opts.provider = provider
        self.cfg = config or load_config()
        if opts.dry_run is not None:
            self.cfg.dry_run = opts.dry_run
        self.cfg.confirmations = opts.confirmations
        self.cfg.risk_threshold = opts.risk_threshold
        self._provider_spec = opts.provider
        self._confirm = confirm
        self._injected_capturer = capturer
        self._provider = None  # type: ignore[assignment]
        self._capturer: Optional[Capturer] = None
        self._safety: Optional[SafetyGate] = None
        self._executor: Optional[Executor] = None
        self._brain: Optional[Brain] = None
        self._closed = False

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self) -> "Agent":
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self._closed:
            raise RuntimeError("Agent is closed")
        self._provider = create_provider(self._provider_spec, self.cfg)
        if self._injected_capturer is not None:
            self._capturer = self._injected_capturer
        else:
            self._capturer = Capturer(
                fps=self.cfg.fps if hasattr(self.cfg, "fps") else 4.0,
                max_edge=getattr(self.cfg, "max_edge", 1280),
                jpeg_quality=getattr(self.cfg, "jpeg_quality", 70),
            )
            self._capturer.start()
        self._safety = SafetyGate(
            threshold=getattr(self.cfg, "risk_threshold", 0.6),
            confirm=terminal_confirm,
            live=not self.cfg.dry_run,
            confirmations=self.cfg.confirmations,
        )
        self._executor = Executor(
            safety=self._safety,
            live=not self.cfg.dry_run,
            confirm=self._confirm,
        )
        self._brain = Brain(
            provider=self._provider,
            safety=self._safety,
            executor=self._executor,
            capturer=self._capturer,
            config=BrainConfig(
                max_turns=getattr(self.cfg, "max_turns", 6),
                max_seconds=getattr(self.cfg, "max_seconds", 120.0),
                max_tokens=getattr(self.cfg, "max_tokens", 600),
                dry_run=self.cfg.dry_run,
            ),
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._executor is not None:
            try:
                self._executor.release_all()
            except Exception:
                pass
        if self._capturer is not None and self._injected_capturer is None:
            self._capturer.stop()

    # ------------------------------------------------------------------ run
    async def run(self, task: str) -> RunResult:
        """Run one task through the planner loop."""
        self._ensure_open()
        assert self._brain is not None
        return await self._brain.run(task)

    def run_sync(self, task: str) -> RunResult:
        """Synchronous wrapper: run one task and block until it finishes."""
        self._ensure_open()
        assert self._brain is not None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            loop = None
        if loop is not None and loop.is_running():
            # We're already inside an event loop; create a task and wait.
            import concurrent.futures

            with concurrent.futures.ThreadPoolExecutor() as pool:
                future = pool.submit(asyncio.run, self._brain.run(task))
                return future.result()
        return asyncio.run(self._brain.run(task))

    # ------------------------------------------------------------------ internals
    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Agent is closed")
        if self._brain is None:
            self.open()

    @property
    def provider(self):
        self._ensure_open()
        return self._provider

    @property
    def safety(self) -> SafetyGate:
        self._ensure_open()
        assert self._safety is not None
        return self._safety

    @property
    def executor(self) -> Executor:
        self._ensure_open()
        assert self._executor is not None
        return self._executor
