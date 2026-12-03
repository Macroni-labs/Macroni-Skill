"""Deterministic task planning and structured-plan validation."""

from __future__ import annotations

import re

from .models import Task, TaskState, TaskStep, Verification

SUPPORTED_ACTIONS = {
    "screenshot",
    "observe",
    "find_text",
    "find_element",
    "find_button",
    "find_input_field",
    "click",
    "double_click",
    "right_click",
    "move_mouse",
    "drag",
    "scroll",
    "type_text",
    "press_key",
    "hotkey",
    "wait",
    "verify",
}

CONDITIONS = {
    "previous_succeeded",
    "previous_failed",
    "text_visible",
    "text_not_visible",
    "element_visible",
}


class PlanValidationError(ValueError):
    """Raised when a task plan is unsupported or malformed."""


class TaskPlanner:
    def __init__(self, store) -> None:
        self.store = store

    def create(self, description: str, steps: list[dict] | None = None) -> Task:
        if not isinstance(description, str) or not description.strip():
            raise ValueError("task description must be a non-empty string")
        task = self.store.create(description.strip())
        if steps is not None:
            task.steps = [self._parse_step(index, step) for index, step in enumerate(steps, 1)]
            task.state = TaskState.PLANNING
        return task

    def plan(self, task: Task) -> Task:
        if not task.steps:
            task.steps = self.parse_natural_language(task.description)
        self.validate(task)
        from .models import TaskState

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
        verification = None
        if raw.get("verification") is not None:
            verification_data = raw["verification"]
            if not isinstance(verification_data, dict):
                raise PlanValidationError(f"{step_id}: verification must be an object")
            verification = Verification(**verification_data)
        return TaskStep(
            id=step_id,
            action=action,
            parameters=dict(raw.get("parameters") or {}),
            dependencies=tuple(raw.get("dependencies") or ()),
            condition=dict(raw["condition"]) if isinstance(raw.get("condition"), dict) else None,
            expected_outcome=str(raw.get("expected_outcome") or ""),
            verification=verification,
            max_retries=int(raw.get("max_retries", 0)),
            allow_retry=bool(raw.get("allow_retry", False)),
            timeout_seconds=float(raw.get("timeout_seconds", 30)),
            approval_token=raw.get("approval_token"),
        )

    def validate(self, task: Task) -> None:
        if not task.steps:
            raise PlanValidationError("task plan must contain at least one step")
        ids: set[str] = set()
        for step in task.steps:
            if step.id in ids:
                raise PlanValidationError(f"duplicate step ID: {step.id}")
            ids.add(step.id)
            if step.action not in SUPPORTED_ACTIONS and step.action not in {"click_element"}:
                raise PlanValidationError(f"{step.id}: unsupported action: {step.action}")
            if step.condition:
                kind = step.condition.get("kind")
                if kind not in CONDITIONS:
                    raise PlanValidationError(f"{step.id}: unsupported condition: {kind}")
                if kind in {"text_visible", "text_not_visible", "element_visible"}:
                    if not isinstance(step.condition.get("value"), str):
                        raise PlanValidationError(f"{step.id}: condition value must be a string")
            if step.action not in {
                "wait",
                "screenshot",
                "observe",
                "find_text",
                "find_element",
                "find_button",
                "find_input_field",
                "verify",
            }:
                if step.action in {
                    "click",
                    "double_click",
                    "right_click",
                    "move_mouse",
                    "drag",
                    "scroll",
                    "type_text",
                    "press_key",
                    "hotkey",
                    "click_element",
                }:
                    if not step.allow_retry and step.max_retries != 0:
                        raise PlanValidationError(
                            f"{step.id}: write action retries require allow_retry=true"
                        )
        for step in task.steps:
            for dependency in step.dependencies:
                if dependency not in ids:
                    raise PlanValidationError(f"{step.id}: unknown dependency: {dependency}")
        if self._has_cycle(task.steps):
            raise PlanValidationError("task plan contains a dependency cycle")

    @staticmethod
    def _has_cycle(steps: list[TaskStep]) -> bool:
        graph = {step.id: set(step.dependencies) for step in steps}
        visiting: set[str] = set()
        visited: set[str] = set()

        def visit(step_id: str) -> bool:
            if step_id in visiting:
                return True
            if step_id in visited:
                return False
            visiting.add(step_id)
            for dependency in graph[step_id]:
                if visit(dependency):
                    return True
            visiting.remove(step_id)
            visited.add(step_id)
            return False

        return any(visit(step.id) for step in steps)
