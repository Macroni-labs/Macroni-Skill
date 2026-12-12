"""Deterministic task planning and structured-plan validation."""

from __future__ import annotations

import re

from .models import Task, TaskState, TaskStep, Verification
from .validation import (
    CONDITIONS,
    SUPPORTED_ACTIONS,
    PlanValidationError,
    validate_task,
)

__all__ = ["CONDITIONS", "SUPPORTED_ACTIONS", "PlanValidationError", "TaskPlanner"]


class TaskPlanner:
    def __init__(self, store) -> None:
        self.store = store

    def create(self, description: str, steps: list[dict] | None = None) -> Task:
        if not isinstance(description, str) or not description.strip():
            raise ValueError("task description must be a non-empty string")
        parsed: list[TaskStep] | None = None
        if steps is not None:
            if not isinstance(steps, list):
                raise PlanValidationError("steps must be a list of objects")
            # Parse before touching the store so a malformed plan leaves nothing behind.
            parsed = [self._parse_step(index, step) for index, step in enumerate(steps, 1)]
        task = self.store.create(description.strip())
        if parsed is not None:
            task.steps = parsed
            task.state = TaskState.PLANNING
        return task

    def plan(self, task: Task) -> Task:
        if task.state not in {TaskState.CREATED, TaskState.PLANNING, TaskState.READY}:
            raise PlanValidationError(f"task cannot be planned from state {task.state.value}")
        if not task.steps:
            task.steps = self.parse_natural_language(task.description)
        self.validate(task)
        task.state = TaskState.READY
        task.touch()
        return task

    def parse_natural_language(self, description: str) -> list[TaskStep]:
        steps: list[TaskStep] = []
        lines = [line.strip() for line in description.splitlines() if line.strip()]
        if len(lines) == 1:
            lines = [description.strip()]

        for index, line in enumerate(lines, 1):
            lowered = line.lower()
            match_wait = re.fullmatch(
                r"(?:wait|sleep)\s+(?:for\s+)?([0-9]+(?:\.[0-9]+)?)\s*(?:seconds?|s)?", lowered
            )
            if match_wait:
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="wait",
                        parameters={"seconds": float(match_wait.group(1))},
                    )
                )
                continue

            if lowered in {"screenshot", "take screenshot", "capture screen"}:
                steps.append(TaskStep(id=f"step_{index}", action="screenshot"))
                continue

            if lowered in {"observe", "observe screen", "scan screen"}:
                steps.append(TaskStep(id=f"step_{index}", action="observe"))
                continue

            match_text = re.fullmatch(r'(?:find|verify)\s+text\s*[:" ]+(.+)', line, re.I)
            if match_text:
                text = match_text.group(1).strip().strip("\"'")
                action = "verify" if lowered.startswith("verify") else "find_text"
                if action == "verify":
                    steps.append(
                        TaskStep(
                            id=f"step_{index}",
                            action="verify",
                            verification=Verification(kind="text_present", text=text),
                            parameters={"text": text},
                        )
                    )
                else:
                    steps.append(
                        TaskStep(
                            id=f"step_{index}",
                            action="find_text",
                            parameters={"text": text},
                        )
                    )
                continue

            match_button = re.fullmatch(r'(?:find\s+)?button\s*[:" ]+(.+)', line, re.I)
            if match_button:
                label = match_button.group(1).strip().strip("\"'")
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="find_button",
                        parameters={"label": label},
                    )
                )
                continue

            match_click = re.fullmatch(r'click\s+button\s*[:" ]+(.+)', line, re.I)
            if match_click:
                label = match_click.group(1).strip().strip("\"'")
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="click_element",
                        parameters={"label": label, "type": "button"},
                        allow_retry=False,
                        max_retries=0,
                    )
                )
                continue

            match_click_point = re.fullmatch(
                r"click\s+(?:at\s+)?\(?([0-9]+(?:\.[0-9]+)?),\s*([0-9]+(?:\.[0-9]+)?)\)?",
                lowered,
            )
            if match_click_point:
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="click",
                        parameters={
                            "x": float(match_click_point.group(1)),
                            "y": float(match_click_point.group(2)),
                            "button": "left",
                            "clicks": 1,
                        },
                        allow_retry=False,
                    )
                )
                continue

            match_type = re.fullmatch(r'type\s*[:" ]+(.+)', line, re.I)
            if match_type:
                text = match_type.group(1).strip().strip("\"'")
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="type_text",
                        parameters={"text": text},
                        allow_retry=False,
                        max_retries=0,
                    )
                )
                continue

            match_press = re.fullmatch(r"press\s+(.+)", line, re.I)
            if match_press:
                key = match_press.group(1).strip().lower()
                steps.append(
                    TaskStep(
                        id=f"step_{index}",
                        action="press_key",
                        parameters={"key": key},
                        allow_retry=False,
                        max_retries=0,
                    )
                )
                continue

            match_hotkey = re.fullmatch(r"hotkey\s+(.+)", line, re.I)
            if match_hotkey:
                keys = [key.strip().lower() for key in match_hotkey.group(1).split("+")]
                if len(keys) >= 2:
                    steps.append(
                        TaskStep(
                            id=f"step_{index}",
                            action="hotkey",
                            parameters={"keys": keys},
                            allow_retry=False,
                            max_retries=0,
                        )
                    )
                    continue

            raise PlanValidationError(f"unsupported natural-language step {index}: {line}")
        return steps

    def _parse_step(self, index: int, raw: dict) -> TaskStep:
        if not isinstance(raw, dict):
            raise PlanValidationError("each step must be an object")
        step_id = str(raw.get("id") or f"step_{index}")
        action = raw.get("action")
        if not isinstance(action, str):
            raise PlanValidationError(f"{step_id}: action must be a string")
        try:
            verification = None
            if raw.get("verification") is not None:
                verification_data = raw["verification"]
                if not isinstance(verification_data, dict):
                    raise PlanValidationError(f"{step_id}: verification must be an object")
                verification = Verification(**verification_data)
            parameters = raw.get("parameters") or {}
            if not isinstance(parameters, dict):
                raise PlanValidationError(f"{step_id}: parameters must be an object")
            dependencies = raw.get("dependencies") or ()
            if not isinstance(dependencies, (list, tuple)):
                raise PlanValidationError(f"{step_id}: dependencies must be a list")
            condition = raw.get("condition")
            if condition is not None and not isinstance(condition, dict):
                raise PlanValidationError(f"{step_id}: condition must be an object")
            max_retries = raw.get("max_retries", 0)
            allow_retry = raw.get("allow_retry", False)
            if isinstance(max_retries, bool) or not isinstance(max_retries, int):
                raise PlanValidationError(f"{step_id}: max_retries must be an integer")
            if not isinstance(allow_retry, bool):
                raise PlanValidationError(f"{step_id}: allow_retry must be a boolean")
            timeout = raw.get("timeout_seconds", 30)
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
                raise PlanValidationError(f"{step_id}: timeout_seconds must be a number")
            return TaskStep(
                id=step_id,
                action=action,
                parameters=dict(parameters),
                dependencies=tuple(dependencies),
                condition=dict(condition) if condition is not None else None,
                expected_outcome=str(raw.get("expected_outcome") or ""),
                verification=verification,
                max_retries=max_retries,
                allow_retry=allow_retry,
                timeout_seconds=float(timeout),
                approval_token=raw.get("approval_token")
                if isinstance(raw.get("approval_token"), str)
                else None,
            )
        except PlanValidationError:
            raise
        except (TypeError, ValueError) as exc:
            raise PlanValidationError(f"{step_id}: {exc}") from exc

    def validate(self, task: Task) -> None:
        validate_task(task)
