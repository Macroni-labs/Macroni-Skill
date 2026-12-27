"""Execute parsed agent commands through Macroni's computer controller.

Each command is validated, safety-checked, then performed on the desktop via
``macro_recorder``'s platform controller. Input operations require local
approval by default (the same approval store the MCP server uses).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from inspect import isawaitable

from PIL import Image

from macro_recorder import (
    ActionRisk,
    ComputerController,
    SecurityEngine,
    get_primary_screen_size,
    osapi,
)
from macro_recorder.vision import VisionEngine
from macroni.commands import Command
from macroni.safety.gate import SafetyGate, Verdict


@dataclass
class ExecResult:
    ok: bool
    events: list[str] = None  # type: ignore[assignment]
    error: str | None = None
    posted_t: float | None = None

    def __post_init__(self) -> None:
        if self.events is None:
            self.events = []


class Executor:
    """Validates and performs one command at a time on the desktop.

    ``security`` is optional; without it every input runs without approval
    (safe only for dry-run / local testing). ``confirm`` is the live-mode
    user prompt used when the safety gate returns ``confirm``.
    """

    def __init__(
        self,
        *,
        controller: ComputerController | None = None,
        security: SecurityEngine | None = None,
        safety: SafetyGate | None = None,
        live: bool = False,
        confirm: Callable[[Command, Verdict], bool | Awaitable[bool]] | None = None,
        vision: VisionEngine | None = None,
        max_retries: int = 2,
        retry_backoff_seconds: float = 0.5,
        max_commands_per_minute: int = 60,
    ) -> None:
        if controller is None:
            controller = ComputerController(osapi, get_primary_screen_size())
        self._controller = controller
        self._security = security
        self._safety = safety or SafetyGate(live=live, confirmations=True)
        self._live = live
        self._confirm = confirm
        self._vision = vision
        self._lock = asyncio.Lock()
        self._held: set[str] = set()
        self._max_retries = max(0, int(max_retries))
        self._retry_backoff = max(0.0, float(retry_backoff_seconds))
        # Rate limiting: max commands per minute to prevent LLM command flooding.
        self._max_commands_per_minute = max(0, int(max_commands_per_minute))
        self._command_timestamps: list[float] = []

    @property
    def max_retries(self) -> int:
        """Maximum number of retries after the initial attempt."""
        return self._max_retries

    # ------------------------------------------------------------------ public API
    async def execute(self, cmd: Command, frame_image: Image.Image | None = None) -> ExecResult:
        """Run one command. Returns an ExecResult; never raises."""
        t0 = time.monotonic()
        last_error: str | None = None
        approved_verdict: Verdict | None = None
        for attempt in range(self._max_retries + 1):
            try:
                async with self._lock:
                    # Rate limit: reject commands exceeding max_commands_per_minute.
                    now = time.monotonic()
                    self._command_timestamps = [
                        ts for ts in self._command_timestamps if now - ts < 60.0
                    ]
                    if len(self._command_timestamps) >= self._max_commands_per_minute:
                        return ExecResult(
                            ok=False,
                            events=[],
                            error=f"rate limited: max {self._max_commands_per_minute} commands per minute",
                            posted_t=t0,
                        )
                    self._command_timestamps.append(now)

                    if approved_verdict is None:
                        verdict = await self._safety.check(cmd)
                        if verdict.action == "deny":
                            return ExecResult(
                                ok=False, events=[], error=f"denied: {verdict.reason}", posted_t=t0
                            )
                        if verdict.action == "confirm":
                            if not self._live:
                                verdict = Verdict(
                                    "allow",
                                    verdict.reason + " (dry-run)",
                                    verdict.risk,
                                )
                            elif self._confirm is not None:
                                try:
                                    confirmation = self._confirm(cmd, verdict)
                                    ok = await confirmation if isawaitable(confirmation) else confirmation
                                except Exception:
                                    ok = False
                                if not ok:
                                    return ExecResult(
                                        ok=False,
                                        events=[],
                                        error=f"denied: {verdict.reason} (not confirmed)",
                                        posted_t=t0,
                                    )
                                verdict = Verdict(
                                    "allow",
                                    verdict.reason + " (confirmed)",
                                    verdict.risk,
                                )
                        approved_verdict = verdict
                    verdict = approved_verdict
                    result = await self._perform(cmd, verdict)
                    result = await self._perform(cmd, verdict)
                    result.posted_t = t0
                    if result.ok or attempt == self._max_retries:
                        return result
                    # Transient failure: retry with backoff.
                    last_error = result.error or "unknown error"
                    await asyncio.sleep(self._retry_backoff * (2**attempt))
            except Exception as exc:  # pragma: no cover - defensive
                last_error = str(exc)
                if attempt == self._max_retries:
                    return ExecResult(ok=False, events=[], error=last_error, posted_t=t0)
                await asyncio.sleep(self._retry_backoff * (2**attempt))
        return ExecResult(ok=False, events=[], error=last_error or "unknown error", posted_t=t0)

    def release_all(self) -> list[str]:
        """Release any held keys/buttons. Returns descriptions of what was released."""
        released = [f"release {k}" for k in sorted(self._held)]
        self._held.clear()
        return released

    # ------------------------------------------------------------------ performance
    async def _perform(self, cmd: Command, verdict: Verdict) -> ExecResult:
        verb = cmd.verb
        args = cmd.args
        events: list[str] = []

        def need_approval(action: str, risk: ActionRisk, parameters: dict) -> None:
            if self._security is None:
                return
            self._security.require_authorized(
                action, risk, approval_token=None, parameters=parameters
            )

        if verb == "click":
            x = float(args["x"])
            y = float(args["y"])
            button = str(args.get("button", "left"))
            clicks = int(args.get("clicks", 1))
            need_approval(
                "click", ActionRisk.MEDIUM, {"x": x, "y": y, "button": button, "clicks": clicks}
            )
            self._controller.click(x, y, button, clicks)
            events.append(f"clicked ({x:.0f},{y:.0f}) {button}")
        elif verb == "double":
            x = float(args["x"])
            y = float(args["y"])
            need_approval(
                "click", ActionRisk.MEDIUM, {"x": x, "y": y, "button": "left", "clicks": 2}
            )
            self._controller.click(x, y, "left", 2)
            events.append(f"double-clicked ({x:.0f},{y:.0f})")
        elif verb == "right_click":
            x = float(args["x"])
            y = float(args["y"])
            need_approval(
                "right_click", ActionRisk.MEDIUM, {"x": x, "y": y, "button": "right", "clicks": 1}
            )
            self._controller.click(x, y, "right", 1)
            events.append(f"right-clicked ({x:.0f},{y:.0f})")
        elif verb == "move":
            x = float(args["x"])
            y = float(args["y"])
            need_approval("move_mouse", ActionRisk.MEDIUM, {"x": x, "y": y})
            self._controller.move_mouse(x, y)
            events.append(f"moved to ({x:.0f},{y:.0f})")
        elif verb == "drag":
            need_approval(
                "drag",
                ActionRisk.HIGH,
                {
                    "start_x": float(args["x1"]),
                    "start_y": float(args["y1"]),
                    "end_x": float(args["x2"]),
                    "end_y": float(args["y2"]),
                },
            )
            self._controller.drag(
                float(args["x1"]), float(args["y1"]), float(args["x2"]), float(args["y2"])
            )
            events.append("dragged")
        elif verb == "scroll":
            need_approval(
                "scroll",
                ActionRisk.MEDIUM,
                {
                    "x": float(args["x"]),
                    "y": float(args["y"]),
                    "dx": float(args["dx"]),
                    "dy": float(args["dy"]),
                },
            )
            self._controller.scroll(
                float(args["x"]), float(args["y"]), float(args["dx"]), float(args["dy"])
            )
            events.append(f"scrolled dx={args['dx']} dy={args['dy']}")
        elif verb == "type":
            text = str(args["text"])
            need_approval("type_text", ActionRisk.MEDIUM, {"text": text})
            n = self._controller.type_text(text)
            events.append(f"typed {n} chars")
        elif verb == "press":
            key = str(args["key"])
            need_approval("press_key", ActionRisk.HIGH, {"key": key})
            self._controller.press_key(key)
            events.append(f"pressed {key}")
        elif verb == "hotkey":
            keys = tuple(args["keys"])
            need_approval("hotkey", ActionRisk.HIGH, {"keys": list(keys)})
            self._controller.hotkey(keys)
            events.append(f"hotkey {'+'.join(keys)}")
        elif verb == "wait":
            ms = float(args["ms"])
            await asyncio.sleep(ms / 1000.0)
            events.append(f"waited {ms:.0f} ms")
        elif verb == "open":
            text = str(args.get("text", ""))
            need_approval("open", ActionRisk.MEDIUM, {"text": text})
            events.append(f"open requested: {text}")
            # Launch or bring forward the app through the platform backend.
            try:
                ok = osapi.launch_app(text)
                if not ok:
                    events[-1] = f"open failed: {text}"
            except Exception as exc:
                events[-1] = f"open error: {exc}"
        elif verb == "list_apps":
            try:
                apps = osapi.list_apps()
                events.append(f"apps: {len(apps)} running")
            except Exception as exc:
                return ExecResult(ok=False, events=[], error=f"list_apps error: {exc}")
        elif verb == "list_windows":
            try:
                windows = osapi.list_windows()
                events.append(f"windows: {len(windows)} visible")
            except Exception as exc:
                return ExecResult(ok=False, events=[], error=f"list_windows error: {exc}")
        elif verb == "focus_window":
            target = str(args.get("target", ""))
            try:
                pid = int(target)
            except ValueError:
                pid = None
            ok = False
            if pid is not None:
                try:
                    ok = osapi.focus_window(pid)
                except Exception:
                    ok = False
            if not ok:
                # Fallback: try matching by name among windows.
                try:
                    for w in osapi.list_windows():
                        if target.lower() in str(w.get("title", "")).lower():
                            ok = osapi.focus_window(int(str(w.get("pid", 0))))  # type: ignore[call-overload]
                            break
                except Exception:  # noqa: S110
                    pass
            if not ok:
                return ExecResult(ok=False, events=[], error=f"could not focus: {target}")
            events.append(f"focused: {target}")
        elif verb == "find_element":
            if self._vision is None:
                return ExecResult(ok=False, events=[], error="find_element requires vision engine")
            label = str(args.get("label", ""))
            matches = self._vision.find_element_by_text(label, limit=1)  # type: ignore[attr-defined]
            if not matches:
                return ExecResult(ok=False, events=[], error=f'no element matching "{label}" found')
            element = matches[0].element
            events.append(
                f'found element "{label}" -> {element.type} at '
                f"({element.center.x:.0f},{element.center.y:.0f})"
            )
        elif verb == "click_text":
            if self._vision is None:
                return ExecResult(ok=False, events=[], error="click_text requires vision engine")
            text = str(args.get("text", ""))
            need_approval(
                "click_text",
                ActionRisk.MEDIUM,
                {"text": text},
            )
            matches = self._vision.find_element_by_text(text, limit=1)  # type: ignore[attr-defined]
            if not matches:
                return ExecResult(ok=False, events=[], error=f'no text matching "{text}" found')
            element = matches[0].element
            self._controller.click(element.center.x, element.center.y, "left", 1)
            events.append(
                f'clicked text "{text}" at ({element.center.x:.0f},{element.center.y:.0f})'
            )
        elif verb == "click_element":
            events.append(f"click_element: {args.get('element_id', '')}")
        elif verb in {"say", "done", "wait_until"}:
            events.append(verb)
        else:
            return ExecResult(ok=False, events=[], error=f"unknown command: {verb}")
        return ExecResult(ok=True, events=events)
