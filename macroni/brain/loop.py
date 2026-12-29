"""The planner loop.

Per turn: take the newest frame, build context, stream the model, parse each
complete command line as it arrives, and execute each one through the safety
gate and executor. When the stream ends, wait for the screen to react, then
start the next turn with the newest frame.

This is the open-skydive brain adapted to run on top of Macroni's desktop
controller.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..act.executor import ExecResult, Executor
from ..capture import Capturer, Frame

from ..commands import Command, MUTATING, Rejected, parse_all, parse_line

from ..commands import MUTATING, Command, parse_all
from ..config import Config  # noqa: F401  (kept for API compatibility)
from ..providers.base import Message, Provider
from ..safety.gate import SafetyGate
from ..telemetry import counter, current_context, histogram, span


@dataclass
class BrainConfig:
    max_turns: int = 6
    max_seconds: float = 120.0
    max_tokens: int = 600
    dry_run: bool = True
    preview: bool = False
    max_commands_per_minute: int = 60


@dataclass
class RunResult:
    status: str  # done | unverified | max_turns | timeout | stopped | error
    summary: str = ""
    turns: int = 0
    commands: int = 0
    error: str | None = None


@dataclass
class PreviewDecision:
    """A user decision about a planned command."""
    command: Command
    action: str  # "approve" | "skip" | "edit"


class Brain:
    def __init__(
        self,
        *,
        provider: Provider,
        safety: SafetyGate,
        executor: Executor,
        capturer: Capturer,
        config: BrainConfig | None = None,
        printer: Callable[[str], None] | None = None,
    ) -> None:
        self.provider = provider
        self.safety = safety
        self.executor = executor
        self.capturer = capturer
        self.cfg = config or BrainConfig()
        self._print = printer or (lambda msg: None)
        self._start: float | None = None
        self._task: str = ""
        self._confirmed: list[str] = []
        self._feedback: list[str] = []
        self._command_count = 0
        self._said: list[str] = []
        self._done_summary: str | None = None

    # ------------------------------------------------------------------ run
    async def run(self, task: str) -> RunResult:
        """Run a task until done, out of turns, timed out, or stopped."""
        self._task = task
        self._start = time.monotonic()
        self._confirmed = []
        self._feedback = []
        self._said = []
        self._done_summary = None
        self._command_count = 0

        first = self.capturer.wait_first(timeout=5.0)
        if first is None:
            return RunResult(
                "error", error="no frames captured (screen capture permission?)", turns=0
            )

        turn = 0
        while turn < self.cfg.max_turns:
            if time.monotonic() - self._start > self.cfg.max_seconds:
                return RunResult(
                    "timeout", summary="timed out", turns=turn, commands=self._command_count
                )
            turn += 1
            self._print(f"turn {turn}: frame #{first.seq} ({first.width}x{first.height})")
            n, stopped, done = await self._turn(turn, first)
            self._command_count += n
            if done:
                return RunResult(
                    "done",
                    summary=self._done_summary or "done",
                    turns=turn,
                    commands=self._command_count,
                )
            if stopped:
                return RunResult(
                    "stopped", summary="stopped", turns=turn, commands=self._command_count
                )
            await self._settle()
            first = self.capturer.newest() or first
        return RunResult(
            "max_turns", summary="max turns reached", turns=turn, commands=self._command_count
        )

    # ------------------------------------------------------------------ one turn
    async def _turn(self, turn: int, frame: Frame) -> tuple[int, bool, bool]:
        """Run one planner turn. Returns (#commands, stopped_early, done).

        When preview mode is on, commands are collected from the model, shown
        to the user for review, and only executed after approval.
        """
        if self.cfg.preview:
            return await self._preview_turn(turn, frame)

        request_id = current_context().request_id if current_context() else None
        with span(
            f"turn_{turn}",
            trace_id=request_id,
            attributes={"turn": turn, "frame_seq": frame.seq},
        ):
            return await self._turn_impl(turn, frame)

    async def _turn_impl(self, turn: int, frame: Frame) -> tuple[int, bool, bool]:
        """Inner turn logic extracted so it can be wrapped in a trace span."""
        context = (
            f"Task: {self._task}\n"
            f"Turn {turn} of {self.cfg.max_turns}.\n"
            f"Screen: {frame.width}x{frame.height}.\n"
            + (f"Recent: {'; '.join(self._confirmed[-4:])}\n" if self._confirmed else "")
            + (f"Feedback: {'; '.join(self._feedback[-4:])}\n" if self._feedback else "")
            + '\nWrite one command per line. When the task is complete, write: done "summary".'
        )
        messages = [
            Message("system", self._system_prompt()),
            Message("user", context),
        ]

        n_cmds = 0
        stopped = False
        done = False
        buffer = ""

        try:
            stream = self.provider.stream(messages, images=[frame], max_tokens=self.cfg.max_tokens)
            async for chunk in stream:
                buffer += chunk
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    n_cmds, stopped, done = await self._process_chunk(line, n_cmds, turn)
                    if done:
                        return n_cmds, stopped, True
                if stopped:
                    break
        except Exception as exc:  # provider or network failure
            self._print(f"provider error: {type(exc).__name__}: {str(exc)[:200]}")
            stopped = True

        # Flush any trailing line without a newline.
        if buffer.strip() and not done:
            n_cmds, stopped, done = await self._process_chunk(buffer, n_cmds, turn)

        return n_cmds, stopped, done

    async def _process_chunk(self, line: str, n_cmds: int, turn: int) -> tuple[int, bool, bool]:
        """Parse and execute one line's worth of commands.

        Non-mutating commands (say, wait, wait_until, list_apps, list_windows)
        run concurrently. Mutating commands run sequentially to preserve order.
        """
        stopped = False
        done = False
        parsed: list[Command] = []
        for p in parse_all(line + "\n"):
            n_cmds += 1
            self._print(f"cmd {turn}.{n_cmds}  {p.raw if isinstance(p, Command) else p}")
            if isinstance(p, Command):
                parsed.append(p)
            else:
                self._feedback.append(f"rejected {p.raw}: {p.reason}")
                counter("commands.rejected", labels={"reason": p.reason})

        if not parsed:
            return n_cmds, stopped, done

        # Separate mutating (sequential) from independent (parallel) commands.
        mutating: list[Command] = []
        independent: list[Command] = []
        for p in parsed:
            if p.verb == "done":
                self._done_summary = p.args.get("text", "done")
                self._print(f"  done: {self._done_summary}")
                return n_cmds, stopped, True
            if p.verb == "say":
                text = p.args.get("text", "")
                self._said.append(text)
                self._print(f'  say: "{text}"')
                continue
            if p.verb in MUTATING:
                mutating.append(p)
            else:
                independent.append(p)

        # Run independent commands concurrently.
        if independent:
            results = await asyncio.gather(
                *[self.executor.execute(p, frame_image=None) for p in independent],
                return_exceptions=True,
            )
            for p, res in zip(independent, results, strict=False):
                if isinstance(res, BaseException):
                    self._feedback.append(f"{p.raw}: error: {res}")
                    counter("commands.errored", labels={"verb": p.verb})
                    continue
                self._report(p, res)
                if not res.ok:
                    self._feedback.append(f"{p.raw}: {res.error}")
                    counter("commands.denied", labels={"verb": p.verb})
                else:
                    counter("commands.executed", labels={"verb": p.verb})

        # Run mutating commands sequentially.
        for p in mutating:
            res = await self.executor.execute(p, frame_image=None)
            self._report(p, res)
            if not res.ok:
                self._feedback.append(f"{p.raw}: {res.error}")
                counter("commands.denied", labels={"verb": p.verb})
            else:
                counter("commands.executed", labels={"verb": p.verb})

        return n_cmds, stopped, done

    # ------------------------------------------------------------------ preview turn
    async def _preview_turn(self, turn: int, frame: Frame) -> tuple[int, bool, bool]:
        """Run one planner turn with preview mode.

        Commands are collected from the model, shown to the user for review,
        and only executed after approval. Returns (#commands, stopped_early, done).
        """
        context = (
            f"Task: {self._task}\n"
            f"Turn {turn} of {self.cfg.max_turns}.\n"
            f"Screen: {frame.width}x{frame.height}.\n"
            + (f"Recent: {'; '.join(self._confirmed[-4:])}\n" if self._confirmed else "")
            + (f"Feedback: {'; '.join(self._feedback[-4:])}\n" if self._feedback else "")
            + '\nWrite one command per line. When the task is complete, write: done "summary".'
        )
        messages = [
            Message("system", self._system_prompt()),
            Message("user", context),
        ]

        n_cmds = 0
        stopped = False
        done = False
        buffer = ""

        try:
            stream = self.provider.stream(messages, images=[frame], max_tokens=self.cfg.max_tokens)
            async for chunk in stream:
                buffer += chunk
                while "\n" in buffer:
                    line, buffer = buffer.split("\n", 1)
                    n_cmds, stopped, done = await self._preview_process_chunk(
                        line, n_cmds, turn
                    )
                    if done:
                        return n_cmds, stopped, True
                    if stopped:
                        break
        except Exception as exc:  # provider or network failure
            self._print(f"provider error: {type(exc).__name__}: {str(exc)[:200]}")
            stopped = True

        # Flush any trailing line without a newline.
        if buffer.strip() and not done:
            n_cmds, stopped, done = await self._preview_process_chunk(buffer, n_cmds, turn)

        return n_cmds, stopped, done

    async def _preview_process_chunk(
        self, line: str, n_cmds: int, turn: int
    ) -> tuple[int, bool, bool]:
        """Parse commands from one line and collect them for preview.

        Does not execute anything. Returns parsed commands so the caller can
        present them for review.
        """
        stopped = False
        done = False
        parsed: list[Command | Rejected] = []
        for p in parse_all(line + "\n"):
            n_cmds += 1
            self._print(f"cmd {turn}.{n_cmds}  {p.raw if isinstance(p, Command) else p}")
            if isinstance(p, Command):
                parsed.append(p)
            else:
                self._feedback.append(f"rejected {p.raw}: {p.reason}")

        if not parsed:
            return n_cmds, stopped, done

        # Separate mutating (sequential) from independent (parallel) commands.
        mutating: list[Command] = []
        independent: list[Command] = []
        for p in parsed:
            if p.verb == "done":
                self._done_summary = p.args.get("text", "done")
                self._print(f"  done: {self._done_summary}")
                return n_cmds, stopped, True
            if p.verb == "say":
                text = p.args.get("text", "")
                self._said.append(text)
                self._print(f'  say: "{text}"')
                continue
            if p.verb in MUTATING:
                mutating.append(p)
            else:
                independent.append(p)

        # Collect all commands for review (mutating + independent + say).
        all_commands = mutating + independent

        # Present the plan to the user for review.
        decisions = await self._review_plan(all_commands, turn)

        # Execute only approved commands, in original order.
        for p, decision in zip(all_commands, decisions):
            if decision.action == "skip":
                self._print(f"  skip {turn}.{p.raw}")
                self._feedback.append(f"{p.raw} (skipped by user)")
                continue
            if decision.action == "edit":
                self._print(f"  edit {turn}.{decision.command.raw}")
            # Execute through the existing executor and safety gate.
            # decision.command reflects any edits made during review.
            cmd_to_execute = decision.command
            res = await self.executor.execute(cmd_to_execute, frame_image=None)
            self._report(cmd_to_execute, res)
            if not res.ok:
                self._feedback.append(f"{cmd_to_execute.raw}: {res.error}")
                # Stop the turn if a mutating command was denied or errored hard.
                if cmd_to_execute.verb in MUTATING and ("denied" in (res.error or "") or "error" in (res.error or "")):
                    stopped = True
                    break

        return n_cmds, stopped, done

    async def _review_plan(
        self, commands: list[Command], turn: int
    ) -> list[PreviewDecision]:
        """Present the planned commands to the user and collect decisions.

        The user can approve all, skip individual commands, or edit commands
        before execution.
        """
        self._print(f"\n--- Planned commands for turn {turn} ---")
        for i, cmd in enumerate(commands, 1):
            self._print(f"  {i}. {cmd.raw}")
        self._print("  a) approve all   s) skip one   e) edit one   c) cancel all")
        self._print("--------------------------------------------------")

        choice = await self._prompt_choice()
        if choice == "cancel":
            return [PreviewDecision(cmd, "skip") for cmd in commands]
        if choice == "approve_all":
            return [PreviewDecision(cmd, "approve") for cmd in commands]
        if choice == "skip_one":
            idx = await self._prompt_command_index(len(commands))
            if idx is None:
                return [PreviewDecision(cmd, "approve") for cmd in commands]
            decisions = [PreviewDecision(cmd, "approve") for cmd in commands]
            decisions[idx] = PreviewDecision(commands[idx], "skip")
            return decisions
        if choice == "edit_one":
            idx = await self._prompt_command_index(len(commands))
            if idx is None:
                return [PreviewDecision(cmd, "approve") for cmd in commands]
            edited = await self._prompt_edit(commands[idx])
            if edited is None:
                # Edit cancelled; approve original.
                return [PreviewDecision(cmd, "approve") for cmd in commands]
            decisions = [PreviewDecision(cmd, "approve") for cmd in commands]
            decisions[idx] = PreviewDecision(edited, "approve")
            return decisions

        # Unknown choice: approve all as safe default.
        return [PreviewDecision(cmd, "approve") for cmd in commands]

    async def _prompt_choice(self) -> str:
        """Prompt the user for a plan review choice."""
        import asyncio

        loop = asyncio.get_running_loop()
        try:
            answer = await loop.run_in_executor(None, input, "Choice [a/s/e/c]: ")
        except (EOFError, KeyboardInterrupt):
            return "cancel"
        answer = answer.strip().lower()
        if answer in {"a", "approve", "approve all"}:
            return "approve_all"
        if answer in {"s", "skip", "skip one"}:
            return "skip_one"
        if answer in {"e", "edit", "edit one"}:
            return "edit_one"
        if answer in {"c", "cancel", "cancel all"}:
            return "cancel"
        # Default to approve all for unknown input.
        return "approve_all"

    async def _prompt_command_index(self, count: int) -> int | None:
        """Prompt the user to select a command by number (1-based)."""
        import asyncio

        loop = asyncio.get_running_loop()
        try:
            raw = await loop.run_in_executor(
                None, input, f"Command number (1-{count}): "
            )
        except (EOFError, KeyboardInterrupt):
            return None
        try:
            idx = int(raw.strip()) - 1
            if 0 <= idx < count:
                return idx
        except ValueError:
            pass
        return None

    async def _prompt_edit(self, cmd: Command) -> Command | None:
        """Prompt the user to edit a command. Returns the edited Command or None if cancelled."""
        import asyncio

        loop = asyncio.get_running_loop()
        try:
            new_text = await loop.run_in_executor(
                None, input, f'Edit command [{cmd.raw}]: '
            )
        except (EOFError, KeyboardInterrupt):
            return None
        new_text = new_text.strip()
        if not new_text:
            return None  # empty = cancel
        # Parse and validate with the existing command parser.
        parsed = parse_line(new_text, index=cmd.index)
        if parsed is None:
            self._print(f"  edit rejected: '{new_text}' is not a valid command")
            return None
        if isinstance(parsed, Rejected):
            self._print(f"  edit rejected: {parsed.reason}")
            return None
        return parsed

    def _report(self, cmd: Command, res: ExecResult) -> None:
        if res.ok:
            evs = " ".join(res.events)
            self._print(f"  {evs}")
        else:
            self._print(f"  error: {res.error}")

    async def _settle(self) -> None:
        """Wait (bounded) until the screen shows a reaction to our last action."""
        if self.cfg.dry_run:
            return
        before = self.capturer.newest()
        before_seq = before.seq if before else -1
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            await asyncio.sleep(0.1)
            f = self.capturer.newest()
            if f is not None and f.seq != before_seq:
                break

    @staticmethod
    def _system_prompt() -> str:
        return (
            "You are a desktop agent. You see the screen and control the mouse "
            "and keyboard. Write one command per line:\n"
            "  click X Y          - click at screen coordinates\n"
            "  double X Y         - double-click\n"
            "  right_click X Y    - right-click\n"
            "  move X Y           - move the pointer\n"
            "  drag X1 Y1 X2 Y2   - drag between points\n"
            "  scroll X Y DX DY   - scroll\n"
            '  type "text"        - type text\n'
            "  press KEY          - press a key (enter, escape, tab, ...)\n"
            "  hotkey KEY+KEY     - key combo (cmd+c)\n"
            "  wait MS            - pause (milliseconds)\n"
            '  say "reply"        - reply to the user\n'
            '  done "summary"     - mark the task complete\n'
            "Coordinates are logical screen points. When finished, write done."
        )
