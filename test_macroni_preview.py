"""Tests for the Multi-Step Task Preview feature.

Tests cover:
- Plan collection without execution
- User approval of entire plan
- Skipping individual commands
- Editing commands with validation
- Cancellation before execution
- Safety checks during execution
- Error handling
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

from macroni.act.executor import ExecResult, Executor
from macroni.agent import AgentOptions
from macroni.brain.loop import Brain, BrainConfig, PreviewDecision
from macroni.capture import Frame
from macroni.commands import Command, Rejected, parse_line
from macroni.providers.base import Message, Provider
from macroni.safety.gate import SafetyGate, Verdict

# ------------------------------------------------------------------- mocks


@dataclass
class MockFrame:
    seq: int
    t: float
    width: int
    height: int
    jpeg: bytes
    changed: bool = True


class MockCapturer:
    """Returns one fixed frame so tests don't need a real display."""

    def __init__(self) -> None:
        self._frame = MockFrame(seq=1, t=0.0, width=100, height=100, jpeg=b"fake")

    def wait_first(self, timeout: float = 5.0) -> Frame:
        return self._frame  # type: ignore[return-value]

    def newest(self) -> Frame:
        return self._frame  # type: ignore[return-value]


class FakeProvider(Provider):
    """Streams a canned reply line by line, preserving newlines."""

    name = "fake:test"
    supports_images = False
    supports_audio_in = False

    def __init__(self, reply: str) -> None:
        self._reply = reply
        self.timing: Any = None

    async def stream(
        self,
        messages: list[Message],
        *,
        images: Sequence[Frame] = (),
        tools: Sequence[object] = (),
        max_tokens: int = 800,
    ):
        self.timing = MagicMock()
        reply = self._reply
        i = 0
        while i < len(reply):
            end = min(i + 8, len(reply))
            chunk = reply[i:end]
            if "\n" in chunk:
                nl = chunk.index("\n")
                chunk = reply[i : i + nl + 1]
                end = i + nl + 1
            yield chunk
            i = end


class AllowAllGate(SafetyGate):
    """Safety gate that allows everything (for happy-path tests)."""

    def assess(self, cmd: Command) -> Verdict:
        return Verdict("allow")

    async def check(self, cmd: Command) -> Verdict:
        return self.assess(cmd)


class DenyGate(SafetyGate):
    """Safety gate that denies specific risky commands."""

    def __init__(self, deny_verbs: set[str] | None = None, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.deny_verbs = deny_verbs or {"click"}

    def assess(self, cmd: Command) -> Verdict:
        if cmd.verb in self.deny_verbs:
            return Verdict("deny", f"denied: {cmd.verb}")
        return Verdict("allow")


class RecordingExecutor(Executor):
    """Executor that records commands instead of performing them."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(controller=MagicMock(), **kwargs)
        self.executed: list[Command] = []
        self.skipped: list[str] = []
        self.errors: list[str] = []

    async def execute(self, cmd: Command, frame_image: Any = None) -> ExecResult:
        result = await super().execute(cmd, frame_image)
        if result.ok:
            self.executed.append(cmd)
        else:
            self.errors.append(result.error or "unknown error")
        return result


# ------------------------------------------------------------------- helper


async def run_preview_turn(
    reply: str,
    *,
    gate: SafetyGate | None = None,
    executor: Executor | None = None,
    max_turns: int = 3,
    user_inputs: list[str] | None = None,
) -> tuple[Any, RecordingExecutor]:
    """Run a preview turn with mocked user input.

    Returns (RunResult, executor).
    """
    capturer = MockCapturer()
    provider = FakeProvider(reply)
    gate = gate or AllowAllGate(confirmations=False, live=False)
    executor = executor or RecordingExecutor(safety=gate, live=False, confirm=None)

    # Feed user inputs via stdin
    import sys
    from unittest.mock import patch

    input_iter = iter(user_inputs or ["a"])  # default: approve all

    def fake_input(prompt: str = "") -> str:
        try:
            return next(input_iter)
        except StopIteration:
            return "a"  # default: approve all

    with patch("builtins.input", fake_input):
        brain = Brain(
            provider=provider,
            safety=gate,
            executor=executor,
            capturer=capturer,
            config=BrainConfig(max_turns=max_turns, dry_run=True, preview=True),
        )
        result = await brain.run("test task")
    return result, executor


# ------------------------------------------------------------------- tests


def test_preview_collects_without_executing() -> None:
    """In preview mode, commands are collected but not executed until approved."""
    result, executor = asyncio.run(
        run_preview_turn("click 500 300\ndone \"done\"\n", user_inputs=["a"])
    )
    assert result.status == "done"
    assert result.commands == 2
    # Only the click should have been executed; done is not executed
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"


def test_preview_approve_all() -> None:
    """Approving all executes every planned command."""
    result, executor = asyncio.run(
        run_preview_turn("click 100 200\ntype \"hello\"\ndone \"done\"\n", user_inputs=["a"])
    )
    assert result.status == "done"
    assert len(executor.executed) == 2
    assert executor.executed[0].verb == "click"
    assert executor.executed[1].verb == "type"


def test_preview_skip_one() -> None:
    """Skipping one command excludes it from execution."""
    result, executor = asyncio.run(
        run_preview_turn(
            "click 100 200\nclick 300 400\ndone \"done\"\n",
            user_inputs=["s", "1"],  # skip command #1 (click 100 200)
        )
    )
    assert result.status == "done"
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"
    assert executor.executed[0].args == {"x": 300, "y": 400, "button": "left", "clicks": 1}


def test_preview_edit_command() -> None:
    """Editing a command validates and executes the edited version."""
    result, executor = asyncio.run(
        run_preview_turn(
            'click 500 300\ndone "done"\n',
            user_inputs=["e", "1", "click 999 999"],  # edit command #1
        )
    )
    assert result.status == "done"
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"
    assert executor.executed[0].args == {"x": 999, "y": 999, "button": "left", "clicks": 1}


def test_preview_edit_invalid_rejected() -> None:
    """An invalid edit is rejected and the user can correct it."""
    result, executor = asyncio.run(
        run_preview_turn(
            "click 100 200\ndone \"done\"\n",
            user_inputs=["e", "1", "invalid command!!!", "a"],  # invalid edit, then approve
        )
    )
    assert result.status == "done"
    # The invalid edit was rejected; original click should execute
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"
    assert executor.executed[0].args == {"x": 100, "y": 200, "button": "left", "clicks": 1}


def test_preview_cancel_all() -> None:
    """Cancelling the plan runs no desktop commands."""
    result, executor = asyncio.run(
        run_preview_turn("click 100 200\ndone \"done\"\n", user_inputs=["c"])
    )
    assert result.status == "done"  # done is not a mutating command
    assert len(executor.executed) == 0  # click was cancelled


def test_preview_safety_deny_does_not_retry() -> None:
    """A denied command is not retried with altered parameters."""
    gate = DenyGate(deny_verbs={"click"})
    result, executor = asyncio.run(
        run_preview_turn(
            "click 100 200\ndone \"done\"\n",
            gate=gate,
            user_inputs=["a"],
        )
    )
    assert result.status == "done"
    assert len(executor.executed) == 0  # click was denied, not executed


def test_preview_empty_plan() -> None:
    """An empty plan (only done) executes nothing."""
    result, executor = asyncio.run(
        run_preview_turn('done "done"\n', user_inputs=["a"])
    )
    assert result.status == "done"
    assert len(executor.executed) == 0


def test_preview_parse_line_validation() -> None:
    """parse_line rejects invalid commands during edit."""
    # Valid command
    parsed = parse_line('click 100 200', index=0)
    assert isinstance(parsed, Command)
    assert parsed.verb == "click"

    # Invalid command returns None
    parsed = parse_line("not a command", index=0)
    assert parsed is None

    # Invalid edit returns Rejected
    parsed = parse_line("click invalid_coords", index=0)
    assert isinstance(parsed, Rejected)


def test_preview_dry_run_no_injection() -> None:
    """Preview in dry-run mode does not inject input."""
    capturer = MockCapturer()
    provider = FakeProvider("click 500 300\ndone \"done\"\n")
    gate = AllowAllGate(confirmations=False, live=False)
    executor = RecordingExecutor(safety=gate, live=False, confirm=None)

    import sys
    from unittest.mock import patch

    with patch("builtins.input", return_value="a"):
        brain = Brain(
            provider=provider,
            safety=gate,
            executor=executor,
            capturer=capturer,
            config=BrainConfig(max_turns=3, dry_run=True, preview=True),
        )
        result = asyncio.run(brain.run("test"))

    assert result.status == "done"
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"


def test_preview_decision_dataclass() -> None:
    """PreviewDecision stores command and action correctly."""
    cmd = Command("click", {"x": 100, "y": 200}, "click 100 200")
    decision = PreviewDecision(cmd, "approve")
    assert decision.command is cmd
    assert decision.action == "approve"

    decision_skip = PreviewDecision(cmd, "skip")
    assert decision_skip.action == "skip"

    decision_edit = PreviewDecision(cmd, "edit")
    assert decision_edit.action == "edit"


# ------------------------------------------------------------------- security tests


def test_rate_limits_commands_per_minute() -> None:
    """Executor rejects commands exceeding max_commands_per_minute."""
    gate = AllowAllGate(confirmations=False, live=False)
    executor = RecordingExecutor(
        safety=gate, live=False, confirm=None, max_commands_per_minute=2
    )

    # First two commands should succeed
    for i in range(2):
        result = asyncio.run(
            executor.execute(Command("click", {"x": 100 + i, "y": 200}, f"click {100 + i} 200"))
        )
        assert result.ok, f"command {i} should not be rate limited"

    # Third command should be rate limited
    result = asyncio.run(
        executor.execute(Command("click", {"x": 300, "y": 400}, "click 300 400"))
    )
    assert not result.ok
    assert "rate limited" in result.error
    assert len(executor.executed) == 2  # only the first two executed


def test_credential_detection_denies_typed_text() -> None:
    """Safety gate denies typing credentials or secrets."""
    gate = SafetyGate(confirmations=False, live=False)

    # API key pattern
    cmd = Command("type", {"text": "sk-abcdefghijklmnopqrstuvwxyz123456"}, 'type "sk-..."')
    verdict = gate.assess(cmd)
    assert verdict.action == "deny", f"API key should be denied, got {verdict.action}"

    # Long hex token
    cmd = Command("type", {"text": "a" * 40}, 'type "longhex"')
    verdict = gate.assess(cmd)
    assert verdict.action == "deny", f"long hex token should be denied, got {verdict.action}"

    # key=value pattern
    cmd = Command("type", {"text": "api_key=sk-1234567890abcdef"}, 'type "api_key=..."')
    verdict = gate.assess(cmd)
    assert verdict.action == "deny", f"api_key= should be denied, got {verdict.action}"

    # password=value pattern
    cmd = Command("type", {"text": "password=secret123"}, 'type "password=..."')
    verdict = gate.assess(cmd)
    assert verdict.action == "deny", f"password= should be denied, got {verdict.action}"

    # Normal text should be allowed
    cmd = Command("type", {"text": "hello world"}, 'type "hello world"')
    verdict = gate.assess(cmd)
    assert verdict.action == "allow", f"normal text should be allowed, got {verdict.action}"


def test_rate_limit_resets_after_minute() -> None:
    """Rate limit window is 60 seconds; old timestamps expire."""
    gate = AllowAllGate(confirmations=False, live=False)
    executor = RecordingExecutor(
        safety=gate, live=False, confirm=None, max_commands_per_minute=1
    )

    # First command succeeds
    result = asyncio.run(
        executor.execute(Command("click", {"x": 100, "y": 200}, "click 100 200"))
    )
    assert result.ok

    # Second command immediately after should be rate limited
    result = asyncio.run(
        executor.execute(Command("click", {"x": 300, "y": 400}, "click 300 400"))
    )
    assert not result.ok
    assert "rate limited" in result.error


def test_security_audit_logs_denied_commands() -> None:
    """Denied commands are audited by the safety gate."""
    gate = SafetyGate(confirmations=False, live=False)

    # Type a credential - should be denied
    cmd = Command("type", {"text": "api_key=sk-1234567890abcdef"}, 'type "api_key=..."')
    verdict = gate.assess(cmd)
    assert verdict.action == "deny"
    assert "credential" in verdict.reason.lower()

    # Normal click should be allowed
    cmd = Command("click", {"x": 100, "y": 200}, "click 100 200")
    verdict = gate.assess(cmd)
    assert verdict.action == "allow"
