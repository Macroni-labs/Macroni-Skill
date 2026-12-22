"""End-to-end tests for the Macroni agent with mocked vision.

These tests verify the full planner loop (provider -> parser -> safety gate ->
executor) without touching the real screen or requiring an LLM API key.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from unittest.mock import MagicMock

from macroni.act.executor import ExecResult, Executor
from macroni.agent import AgentOptions
from macroni.brain.loop import Brain, BrainConfig
from macroni.capture import Frame
from macroni.commands import Command, parse_all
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


class RecordingExecutor(Executor):
    """Executor that records commands instead of performing them."""

    def __init__(self, **kwargs: Any) -> None:
        # Executor otherwise queries the real display size during construction
        # (via Tk), which is unavailable on headless CI runners.
        super().__init__(controller=MagicMock(), **kwargs)
        self.executed: list[Command] = []

    async def execute(self, cmd: Command, frame_image: Any = None) -> ExecResult:
        self.executed.append(cmd)
        return ExecResult(ok=True, events=[f"ran {cmd.verb}"])


# ------------------------------------------------------------------- tests


def test_parse_semantic_commands() -> None:
    """The grammar parses click_text, find_element, open, list_apps, list_windows."""
    lines = 'click_text "Submit"\nfind_element "Search"\nopen "Safari"\nlist_apps\nlist_windows\ndone "done"\n'  # noqa: E501
    parsed = parse_all(lines)
    verbs = [p.verb for p in parsed if isinstance(p, Command)]
    assert verbs == ["click_text", "find_element", "open", "list_apps", "list_windows", "done"]


def test_agent_runs_to_done() -> None:
    """A fake provider that emits click + done ends the run with status=done."""
    capturer = MockCapturer()
    provider = FakeProvider('click 500 300\ndone "clicked and done"\n')
    safety = AllowAllGate(confirmations=False, live=False)
    executor = RecordingExecutor(safety=safety, live=False, confirm=None)
    brain = Brain(
        provider=provider,
        safety=safety,
        executor=executor,
        capturer=capturer,
        config=BrainConfig(max_turns=3, dry_run=True),
    )
    result = asyncio.run(brain.run("click then finish"))
    assert result.status == "done"
    assert result.commands == 2
    assert result.summary == "clicked and done"
    assert len(executor.executed) == 1
    assert executor.executed[0].verb == "click"


def test_agent_respects_max_turns() -> None:
    """A provider that never says done results in max_turns."""
    capturer = MockCapturer()
    provider = FakeProvider("wait 100\nwait 100\nwait 100\nwait 100\nwait 100\nwait 100\n")
    safety = AllowAllGate(confirmations=False, live=False)
    executor = RecordingExecutor(safety=safety, live=False, confirm=None)
    brain = Brain(
        provider=provider,
        safety=safety,
        executor=executor,
        capturer=capturer,
        config=BrainConfig(max_turns=2, dry_run=True),
    )
    result = asyncio.run(brain.run("wait forever"))
    assert result.status == "max_turns"


def test_agent_options_defaults() -> None:
    """AgentOptions has sensible defaults."""
    opts = AgentOptions()
    assert opts.dry_run is True
    assert opts.max_turns == 6
    assert opts.confirmations is True


def test_click_text_command_parses() -> None:
    """click_text with quoted text parses correctly."""
    parsed = parse_all('click_text "Submit"\n')
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "click_text"
    assert cmd.args["text"] == "Submit"


def test_find_element_command_parses() -> None:
    """find_element with quoted label parses correctly."""
    parsed = parse_all('find_element "Search"\n')
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "find_element"
    assert cmd.args["label"] == "Search"


def test_open_command_parses() -> None:
    """open with quoted app name parses correctly."""
    parsed = parse_all('open "Safari"\n')
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "open"
    assert cmd.args["text"] == "Safari"


def test_list_apps_command_parses() -> None:
    """list_apps parses with no arguments."""
    parsed = parse_all("list_apps\n")
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "list_apps"
    assert cmd.args == {}


def test_list_windows_command_parses() -> None:
    """list_windows parses with no arguments."""
    parsed = parse_all("list_windows\n")
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "list_windows"
    assert cmd.args == {}


def test_focus_window_command_parses() -> None:
    """focus_window with a pid or name parses correctly."""
    parsed = parse_all('focus_window "1234"\n')
    assert len(parsed) == 1
    cmd = parsed[0]
    assert isinstance(cmd, Command)
    assert cmd.verb == "focus_window"
    assert cmd.args["target"] == "1234"
