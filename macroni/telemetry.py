"""Observability and instrumentation for Macroni.

Provides structured logging, RED metrics, distributed tracing with correlation
IDs, and telemetry events. Every component emits structured events so operators
can answer: what is the system doing, where is it slow, and why did it fail.

Instrumentation is written alongside features, not as a post-launch add-on.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import time
import uuid
from collections import defaultdict, deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Optional


# ------------------------------------------------------------------- logging
_LOGGER = logging.getLogger("macroni")
_HANDLER_INSTALLED = False


def _install_handler() -> None:
    """Install a JSON-structured handler once."""
    global _HANDLER_INSTALLED
    if _HANDLER_INSTALLED:
        return
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(_JsonFormatter())
    _LOGGER.addHandler(handler)
    _LOGGER.setLevel(os.environ.get("MACRONI_LOG_LEVEL", "INFO").upper())
    _HANDLER_INSTALLED = True


class _JsonFormatter(logging.Formatter):
    """Emit each log record as a single JSON object with stable fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": self.formatTime(record),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        # Correlation context, if present.
        for key in ("request_id", "task_id", "turn", "command", "event"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        # Extra structured fields, if any.
        extra = getattr(record, "fields", None)
        if isinstance(extra, dict):
            payload.update(extra)
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, sort_keys=True)


def _event_logger() -> logging.Logger:
    _install_handler()
    return _LOGGER


def log_event(
    event: str,
    *,
    level: str = "info",
    request_id: str | None = None,
    task_id: str | None = None,
    turn: int | None = None,
    command: str | None = None,
    fields: dict[str, Any] | None = None,
) -> None:
    """Emit one structured log event.

    Example::

        log_event(
            "command_executed",
            level="info",
            request_id=req_id,
            turn=3,
            command="click 500 300",
            fields={"duration_ms": 42, "result": "ok"},
        )
    """
    logger = _event_logger()
    level_no = getattr(logging, level.upper(), logging.INFO)
    record = logging.LogRecord(
        name=logger.name,
        level=level_no,
        pathname="",
        lineno=0,
        msg="",
        args=(),
        exc_info=None,
    )
    record.request_id = request_id
    record.task_id = task_id
    record.turn = turn
    record.command = command
    record.event = event
    record.fields = fields or {}
    logger.handle(record)


# ------------------------------------------------------------------- metrics
@dataclass
class _MetricPoint:
    name: str
    value: float
    labels: tuple[tuple[str, str], ...]
    t: float


class MetricsRegistry:
    """Thread-safe in-process metrics registry.

    Counters and histograms are the two metric kinds. Counters only increase;
    histograms record a distribution of values (latency, size, etc.).
    """

    def __init__(self) -> None:
        self._lock = __import__("threading").Lock()
        self._counters: dict[tuple[str, tuple[tuple[str, str], ...]], float] = (
            defaultdict(float)
        )
        self._histograms: dict[
            tuple[str, tuple[tuple[str, str], ...]], deque[float]
        ] = defaultdict(deque)
        self._max_histogram = 1000

    def inc(
        self,
        name: str,
        value: float = 1.0,
        labels: dict[str, str] | None = None,
    ) -> None:
        """Increment a counter."""
        key = (name, tuple(sorted((labels or {}).items())))
        with self._lock:
            self._counters[key] += value

    def observe(
        self,
        name: str,
        value: float,
        labels: dict[str, str] | None = None,
    ) -> None:
        """Record one observation in a histogram."""
        key = (name, tuple(sorted((labels or {}).items())))
        with self._lock:
            bucket = self._histograms[key]
            bucket.append(value)
            if len(bucket) > self._max_histogram:
                bucket.popleft()

    def snapshot(self) -> dict[str, Any]:
        """Return a snapshot of all counters and histograms."""
        with self._lock:
            counters: dict[str, Any] = {}
            for (name, labels), value in self._counters.items():
                counters.setdefault(name, {})[json.dumps(labels, sort_keys=True)] = value
            histograms: dict[str, Any] = {}
            for (name, labels), values in self._histograms.items():
                if not values:
                    continue
                sorted_vals = sorted(values)
                n = len(sorted_vals)
                entry: dict[str, Any] = {
                    "count": n,
                    "sum": sum(sorted_vals),
                    "min": sorted_vals[0],
                    "max": sorted_vals[-1],
                    "p50": sorted_vals[int(n * 0.50)],
                    "p95": sorted_vals[int(n * 0.95)],
                    "p99": sorted_vals[int(n * 0.99)],
                }
                histograms.setdefault(name, {})[json.dumps(labels, sort_keys=True)] = entry
        return {"counters": counters, "histograms": histograms}

    def reset(self) -> None:
        with self._lock:
            self._counters.clear()
            self._histograms.clear()


# Module-level registry (singleton).
_METRICS: MetricsRegistry | None = None


def metrics() -> MetricsRegistry:
    global _METRICS
    if _METRICS is None:
        _METRICS = MetricsRegistry()
    return _METRICS


def counter(name: str, value: float = 1.0, labels: dict[str, str] | None = None) -> None:
    """Increment a counter metric."""
    metrics().inc(name, value, labels)


def histogram(name: str, value: float, labels: dict[str, str] | None = None) -> None:
    """Record one observation in a histogram metric."""
    metrics().observe(name, value, labels)


def metrics_snapshot() -> dict[str, Any]:
    """Return a snapshot of all metrics."""
    return metrics().snapshot()


# ------------------------------------------------------------------- tracing
@dataclass
class Span:
    """One span in a distributed trace."""

    span_id: str
    trace_id: str
    name: str
    parent_id: str | None
    start_t: float
    end_t: float | None = None
    status: str = "ok"
    attributes: dict[str, Any] = field(default_factory=dict)
    events: list[dict[str, Any]] = field(default_factory=list)


class Tracer:
    """Minimal distributed tracer.

    Creates spans with trace_id / span_id / parent_id so a single agent turn
    (or one MCP request) can be followed across capture → planner → executor
    → desktop input.
    """

    def __init__(self) -> None:
        self._lock = __import__("threading").Lock()
        self._spans: dict[str, Span] = {}
        self._active: dict[int, str] = {}  # thread id -> span id

    def start_span(
        self,
        name: str,
        *,
        trace_id: str | None = None,
        parent_id: str | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> Span:
        span_id = uuid.uuid4().hex[:16]
        if trace_id is None:
            trace_id = uuid.uuid4().hex[:16]
        span = Span(
            span_id=span_id,
            trace_id=trace_id,
            name=name,
            parent_id=parent_id,
            start_t=time.monotonic(),
            attributes=dict(attributes or {}),
        )
        with self._lock:
            self._spans[span_id] = span
            self._active[__import__("threading").get_ident()] = span_id
        return span

    def finish_span(self, span: Span, *, status: str = "ok") -> None:
        span.end_t = time.monotonic()
        span.status = status
        with self._lock:
            self._active.pop(__import__("threading").get_ident(), None)

    def current_span(self) -> Span | None:
        with self._lock:
            sid = self._active.get(__import__("threading").get_ident())
            if sid is None:
                return None
            return self._spans.get(sid)

    def snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "span_id": s.span_id,
                    "trace_id": s.trace_id,
                    "name": s.name,
                    "parent_id": s.parent_id,
                    "start_t": s.start_t,
                    "end_t": s.end_t,
                    "duration_ms": (
                        (s.end_t - s.start_t) * 1000 if s.end_t is not None else None
                    ),
                    "status": s.status,
                    "attributes": s.attributes,
                    "events": s.events,
                }
                for s in self._spans.values()
            ]


# Module-level tracer (singleton).
_TRACER: Tracer | None = None


def tracer() -> Tracer:
    global _TRACER
    if _TRACER is None:
        _TRACER = Tracer()
    return _TRACER


def start_span(
    name: str,
    *,
    trace_id: str | None = None,
    parent_id: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> Span:
    """Start a new trace span. Returns a span object; call ``span.finish()`` or
    use it as a context manager to end it."""
    return tracer().start_span(name, trace_id=trace_id, parent_id=parent_id, attributes=attributes)


def current_trace_id() -> str | None:
    span = tracer().current_span()
    return span.trace_id if span else None


# ------------------------------------------------------------------- context
@dataclass
class TelemetryContext:
    """Carries request/task/turn identity through one agent run."""

    request_id: str
    task_id: str | None = None
    turn: int | None = None


_CURRENT_CTX: TelemetryContext | None = None


def set_context(ctx: TelemetryContext) -> None:
    global _CURRENT_CTX
    _CURRENT_CTX = ctx


def current_context() -> TelemetryContext | None:
    return _CURRENT_CTX


# ------------------------------------------------------------------- timing
@contextmanager
def span(
    name: str,
    *,
    trace_id: str | None = None,
    parent_id: str | None = None,
    attributes: dict[str, Any] | None = None,
) -> Span:
    """Context manager for tracing one unit of work.

    Example::

        with span("planner_turn", attributes={"turn": 2}):
            ...do work...
    """
    s = tracer().start_span(name, trace_id=trace_id, parent_id=parent_id, attributes=attributes)
    try:
        yield s
    except Exception:
        s.status = "error"
        raise
    finally:
        tracer().finish_span(s)


@contextmanager
def timed(
    name: str,
    labels: dict[str, str] | None = None,
    attributes: dict[str, Any] | None = None,
) -> Span:
    """Time one operation and record a histogram observation.

    Example::

        with timed("provider_call", labels={"provider": "openrouter"}):
            await provider.stream(...)
    """
    s = tracer().start_span(name, attributes=attributes)
    start = time.monotonic()
    try:
        yield s
    except Exception:
        s.status = "error"
        raise
    finally:
        tracer().finish_span(s)
        histogram(name, (time.monotonic() - start) * 1000, labels=labels)
