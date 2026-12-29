---
name: desktop-observability
description: Instruments code so production behavior is visible and diagnosable. Use when adding logging, metrics, tracing, or alerting. Use when shipping any feature that runs in production and you need evidence it works. Use when production issues are reported but you can't tell what happened from the available data.
---

# Desktop Observability and Instrumentation

Macroni provides local computer interaction tools through an MCP server, plus an
LLM-driven agent that plans and executes desktop tasks autonomously. This skill
adds structured logging, RED metrics, distributed tracing, and correlation IDs
so you can answer: what is the agent doing, where is it slow, and why did it
fail?

## Overview

Code you can't observe is code you can't operate. Observability is the ability
to answer "what is the system doing and why?" from the outside, using the
telemetry the code emits. Instrumentation is not a post-launch add-on — it's
written alongside the feature, the same way tests are. If a feature ships
without telemetry, the first user-reported bug becomes archaeology instead of a
query.

This skill instruments the Macroni agent brain so every session emits:

- **Structured logs** — JSON log lines with stable event names, correlation IDs
  (`request_id`, `task_id`), and machine-readable fields
- **RED metrics** — counters and histograms for command execution, denials,
  retries, and latency
- **Distributed tracing** — trace spans with trace_id / span_id / parent_id
  across capture → planner → executor → desktop input

## When to Use

- Building any feature that will run in production
- Adding a new service, endpoint, background job, or external integration
- A production incident took too long to diagnose ("we couldn't tell what
  happened")
- Setting up or reviewing alerting rules
- Reviewing a PR that adds I/O, retries, queues, or cross-service calls

**NOT for:**

- Diagnosing a failure happening right now — use the `debugging-and-error-recovery`
  skill (observability is what makes that skill fast next time)
- Profiling and optimizing measured slowness — use the `performance-optimization`
  skill
- Launch-day monitoring checklists and rollback triggers — see the
  `shipping-and-launch` skill; this skill covers the instrumentation that feeds
  them

## Process

### 1. Define "working" before instrumenting

Telemetry without a question is noise. Before adding any instrumentation, write
down 2–4 questions an on-call engineer will ask about this feature:

```
FEATURE: desktop agent click command
QUESTIONS ON-CALL WILL ASK:
1. What fraction of commands succeed vs get denied by the safety gate?
2. When a command fails permanently, why? (safety gate? rate limit? timeout?)
3. Is the LLM provider slower than usual?
→ Every signal below must help answer one of these.
```

If you can't name the questions, you're not ready to instrument — you'll log
everything and learn nothing.

### 2. Pick the right signal for each question

| Signal | Answers | Cost profile | Example |
|--------|---------|--------------|---------|
| Structured log | "What happened in this specific case?" | Per-event; grows with traffic | `command_executed` with provider error code |
| Metric | "How often / how fast, in aggregate?" | Fixed per series; cheap to query | p99 latency of provider calls |
| Trace | "Where did time go across services?" | Per-request; usually sampled | One slow turn, broken down by hop |

Rule of thumb: metrics tell you **that** something is wrong, traces tell you
**where**, logs tell you **why**.

### 3. Structured logging

Log events, not prose. Every log line is a JSON object with a stable event name
and machine-readable fields:

```json
{
  "ts": "2026-12-28T14:22:01",
  "level": "INFO",
  "logger": "macroni",
  "msg": "agent_session_started",
  "request_id": "a1b2c3d4",
  "event": "agent_session_started",
  "fields": {
    "provider": "openrouter:google/gemini-3.1-flash-lite",
    "dry_run": true,
    "max_turns": 6
  }
}
```

### 4. Correlation IDs

Correlation IDs are mandatory. Generate (or accept) a request ID at the system
boundary and attach it to every log line, span, and outbound call. Without it,
you cannot reconstruct a single request from interleaved logs:

```
request_id → task_id → turn → command
```

### 5. Metrics

For agent tasks, instrument **RED** on every command:

- **R**ate (commands/sec)
- **E**rrors (failure rate — denied vs allowed)
- **D**uration (latency histogram, not average)

Cardinality is the failure mode. Every unique label combination is a separate
time series. Labels must come from small, fixed sets (verb, provider,
status_class). Never use request IDs, raw coordinates, or error message text as
labels — that belongs in logs and traces.

### 6. Distributed tracing

Use trace_id / span_id / parent_id so a single agent turn (or one MCP request)
can be followed across capture → planner → executor → desktop input.

Every agent session creates a root trace span (`agent_session`) with span IDs
for each turn and command.

### 7. Alerting

Alert on **symptoms users feel**, not on causes:

```
SYMPTOM (page-worthy):           CAUSE (dashboard, not a page):
error rate > 1% for 5 min        CPU at 85%
p99 latency > 2s                 one pod restarted
command denial rate > 10%        model provider slow
```

### 8. Verify the telemetry itself

Instrumentation is code; it can be wrong. Before calling the work done:

- Force an error in staging → find it in the logs by `request_id`, confirm
  fields are structured (not `[object Object]`)
- Send test traffic → confirm metric series appear with the expected labels
  and sane values
- Follow one request across services in the tracing UI → no broken spans
- Fire each new alert once (lower the threshold temporarily) → confirm it
  reaches the right channel and the runbook link works

## Common Rationalizations

| Rationalization | Reality |
|-----------------|---------|
| "I'll add logging after it works" | "After" becomes "after the first incident", which is the most expensive moment to discover you're blind. Instrument as you build. |
| "More logs = more observability" | Unstructured noise makes incidents slower, not faster. Three queryable events beat three hundred prose lines. |
| "console.log is fine for now" | Unstructured output can't be filtered, correlated, or alerted on. The structured logger costs five extra minutes once. |
| "User ID as a metric label makes debugging easier" | It also makes your metrics backend fall over. High-cardinality lookups belong in logs and traces. |

## Red Flags

- A feature PR with retries, queues, or external calls and zero new telemetry
- Log lines built by string interpolation instead of structured fields
- No correlation/request ID — each log line is an orphan
- Metrics labeled with user IDs, raw URLs, or error message text (cardinality bomb)
- Latency tracked as an average with no percentiles
- Alerts that fire daily and get acknowledged without action
- Secrets, tokens, or full request bodies appearing in logs

## Verification

After instrumenting a feature, confirm:

- [ ] The on-call questions for this feature are written down, and each signal maps to one
- [ ] All log output is structured (JSON), with stable event names and a correlation ID on every line
- [ ] No secrets, tokens, or unredacted PII in any log line (spot-check actual output)
- [ ] RED metrics exist for every new command verb and every external dependency, with bounded label sets
- [ ] Latency is a histogram; p95/p99 are queryable
- [ ] A single request can be followed end-to-end in the tracing UI without broken spans
- [ ] Every new alert is symptom-based, has a runbook link, and was test-fired once
- [ ] An induced failure in staging was located via telemetry alone, without reading the source

## Integration with Macroni

This skill is already integrated into Macroni-Skill via `macroni/telemetry.py`:

- **`Capturer`** — change-gated screenshot capture
- **`SafetyGate`** — allow/confirm/deny with credential detection
- **`Executor`** — rate-limited command execution with safety gate
- **`Brain`** — planner loop with trace spans per turn
- **`Agent`** — session lifecycle with trace spans and metrics

## API Reference

### `macroni.telemetry`

- `log_event(event, *, level, request_id, task_id, turn, command, fields)` — emit a structured log event
- `counter(name, value=1, labels=None)` — increment a counter metric
- `histogram(name, value, labels=None)` — record one observation in a histogram
- `metrics_snapshot()` — return a snapshot of all counters and histograms
- `tracer()` — get the singleton tracer
- `start_span(name, *, trace_id, parent_id, attributes)` — start a new trace span
- `current_trace_id()` — get the current trace ID
- `span(name, *, trace_id, parent_id, attributes)` — context manager for tracing one unit of work
- `timed(name, *, labels, attributes)` — context manager for timing one operation
- `set_context(ctx)` / `current_context()` — set/get the telemetry context

## Integration with Other Skills

- **`security-and-hardening`** — security findings should be logged as structured events
- **`debugging-and-error-recovery`** — when the safety gate surfaces a real failure mode, use debugging to localize and fix
- **`performance-optimization`** — RED metrics from this skill feed into performance analysis
