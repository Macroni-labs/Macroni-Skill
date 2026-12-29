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
import sys
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from macro_recorder import ComputerController, get_primary_screen_size, osapi
from macro_recorder.vision import (
    MacOSAccessibilityProvider,
    OpenCVUIDetector,
    TesseractOCRProvider,
    UnsupportedAccessibilityProvider,
    VisionEngine,
    WindowsAccessibilityProvider,
)

from . import commands  # noqa: F401  (ensures the grammar module is imported)
from .act.executor import Executor
from .brain.loop import Brain, BrainConfig, RunResult
from .capture import Capturer
from .commands import Command
from .config import Config, load_config
from .providers import create as create_provider
from .providers.base import Provider
from .safety.gate import SafetyGate, Verdict, terminal_confirm
from .telemetry import (
    TelemetryContext,
    counter,
    current_context,
    histogram,
    metrics_snapshot,
    set_context,
    span,
    tracer,
)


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
    max_retries: int = 2
    retry_backoff_seconds: float = 0.5
    max_commands_per_minute: int = 60
    preview: bool = False


class Agent:
    """Context-managed agent. On close, releases any held input.

    Pass ``capturer`` to inject a custom frame source (e.g. a mock for
    headless testing or a pre-built Capturer). When omitted, Macroni's
    platform screen capture is used.
    """

    def __init__(
        self,
        *,
        provider: str | None = None,
        config: Config | None = None,
        options: AgentOptions | None = None,
        confirm: Callable[[Command, Verdict], bool | Awaitable[bool]] | None = None,
        capturer: Capturer | None = None,
    ) -> None:
        opts = options or AgentOptions()
        self._options = opts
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
        self._provider: Provider | None = None
        self._capturer: Capturer | None = None
        self._safety: SafetyGate | None = None
        self._executor: Executor | None = None
        self._brain: Brain | None = None
        self._closed = False

    # ------------------------------------------------------------------ lifecycle
    def __enter__(self) -> Agent:
        self.open()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def open(self) -> None:
        if self._closed:
            raise RuntimeError("Agent is closed")
        # Create a telemetry context for this agent session so every turn and
        # command carries a stable request_id and task_id across logs/metrics/traces.
        request_id = uuid.uuid4().hex[:16]
        set_context(TelemetryContext(request_id=request_id))
        # Root trace span for the whole agent session.
        self._session_span = tracer().start_span(
            "agent_session",
            attributes={
                "provider": self._provider_spec,
                "dry_run": self.cfg.dry_run,
                "max_turns": self.cfg.max_turns,
            },
        )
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
        self._controller = ComputerController(osapi, get_primary_screen_size())
        # Build a local vision engine so the agent can find elements
        # semantically (OCR / accessibility) without a reference image.
        if sys.platform == "darwin":
            accessibility = MacOSAccessibilityProvider()
        elif sys.platform.startswith("win"):
            accessibility = WindowsAccessibilityProvider()
        else:
            accessibility = UnsupportedAccessibilityProvider()
        vision = VisionEngine(
            self._controller,
            ocr=TesseractOCRProvider(),
            accessibility=accessibility,
            detector=OpenCVUIDetector(),
        )
        self._executor = Executor(
            controller=self._controller,
            safety=self._safety,
            live=not self.cfg.dry_run,
            confirm=self._confirm,
            vision=vision,
            max_retries=opts.max_retries,
            retry_backoff_seconds=opts.retry_backoff_seconds,
            max_commands_per_minute=opts.max_commands_per_minute,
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
                preview=getattr(self.cfg, "preview", False),
            ),
        )
        # Emit session-started event.
        counter("agent.sessions.started", labels={"provider": self._provider_spec})
        log_event(
            "agent_session_started",
            request_id=request_id,
            fields={
                "provider": self._provider_spec,
                "dry_run": self.cfg.dry_run,
                "max_turns": self.cfg.max_turns,
            },
        )

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._executor is not None:
            try:
                self._executor.release_all()
            except Exception:  # noqa: S110 - cleanup must not raise
                pass
        if self._capturer is not None and self._injected_capturer is None:
            self._capturer.stop()
        # Finish the session span and emit session-ended metrics/events.
        if hasattr(self, "_session_span") and self._session_span is not None:
            tracer().finish_span(self._session_span)
        counter("agent.sessions.finished", labels={"provider": self._provider_spec})
        request_id = current_context().request_id if current_context() else None
        log_event(
            "agent_session_finished",
            request_id=request_id,
            fields={"provider": self._provider_spec},
        )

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

    @property
    def stats(self) -> dict[str, object]:
        """Return runtime statistics for observability."""
        self._ensure_open()
        capturer_stats = self._capturer.stats if self._capturer else {}
        return {
            "provider": self._provider_spec,
            "dry_run": self.cfg.dry_run,
            "max_turns": self.cfg.max_turns,
            "max_retries": self.executor.max_retries,
            "capture": capturer_stats,
            "metrics": metrics_snapshot(),
            "trace_spans": tracer().snapshot(),
        }
