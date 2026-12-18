"""Focused tests for the autonomous planner loop."""

import asyncio

from macroni.act.executor import ExecResult
from macroni.brain.loop import Brain, BrainConfig
from macroni.capture import Frame
from macroni.providers.base import Message
from macroni.safety.gate import SafetyGate


class StubCapture:
    def __init__(self, frame=None):
        self.frame = frame

    def wait_first(self, timeout=5.0):
        return self.frame

    def newest(self):
        return self.frame


class ScriptedProvider:
    def __init__(self, script):
        self.script = script
        self.calls = 0

    async def stream(self, messages: list[Message], *, images=(), max_tokens=800, tools=()):
        self.calls += 1
        assert messages[0].role == "system"
        assert images
        assert max_tokens > 0
        for chunk in self.script:
            yield chunk


class RecordingExecutor:
    def __init__(self, ok=True):
        self.ok = ok
        self.commands = []

    async def execute(self, command, *, frame_image=None):
        self.commands.append(command)
        return ExecResult(
            ok=self.ok, events=[command.verb], error="blocked" if not self.ok else None
        )


def frame():
    return Frame(seq=1, t=0.0, width=10, height=10, jpeg=b"jpeg")


def test_brain_runs_commands_and_finishes_from_trailing_done_line():
    provider = ScriptedProvider(['say "Checking"\nclick 2 3\ndone "finished"'])
    executor = RecordingExecutor()
    printed = []
    brain = Brain(
        provider=provider,
        safety=SafetyGate(),
        executor=executor,
        capturer=StubCapture(frame()),
        config=BrainConfig(max_turns=3),
        printer=printed.append,
    )

    result = asyncio.run(brain.run("open a window"))
    assert result.status == "done"
    assert result.summary == "finished"
    assert result.commands == 3
    assert [cmd.verb for cmd in executor.commands] == ["click"]
    assert any('say: "Checking"' in message for message in printed)


def test_brain_reports_missing_frame_and_stops_on_provider_errors():
    missing = Brain(
        provider=ScriptedProvider([]),
        safety=SafetyGate(),
        executor=RecordingExecutor(),
        capturer=StubCapture(),
    )
    result = asyncio.run(missing.run("anything"))
    assert result.status == "error"
    assert "no frames" in result.error

    class BrokenProvider:
        async def stream(self, *_args, **_kwargs):
            raise RuntimeError("offline")
            yield "unreachable"

    messages = []
    brain = Brain(
        provider=BrokenProvider(),
        safety=SafetyGate(),
        executor=RecordingExecutor(),
        capturer=StubCapture(frame()),
        printer=messages.append,
    )
    result = asyncio.run(brain.run("anything"))
    assert result.status == "stopped"
    assert any("provider error: RuntimeError" in message for message in messages)


def test_brain_tracks_rejected_commands_and_executor_feedback_until_max_turns():
    provider = ScriptedProvider(["click\nclick 2 3\n", 'say "still working"\n'])
    executor = RecordingExecutor(ok=False)
    brain = Brain(
        provider=provider,
        safety=SafetyGate(),
        executor=executor,
        capturer=StubCapture(frame()),
        config=BrainConfig(max_turns=2, dry_run=True),
    )
    result = asyncio.run(brain.run("keep trying"))
    assert result.status == "max_turns"
    assert result.turns == 2
    assert result.commands == 6
    assert len(executor.commands) == 2
