"""Structural validation shared by the planner, executor and workflow layer."""

from __future__ import annotations

from math import isfinite
from typing import Any

from .models import Task, TaskStep, Verification

MAX_STEPS_PER_TASK = 100
MAX_DESCRIPTION_LENGTH = 2000

READ_ONLY_ACTIONS = frozenset(
    {
        "screenshot",
        "observe",
        "find_text",
        "find_element",
        "find_button",
        "find_input_field",
        "verify",
        "wait",
    }
)

WRITE_ACTIONS = frozenset(
    {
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
    }
)

SUPPORTED_ACTIONS = READ_ONLY_ACTIONS | WRITE_ACTIONS

CONDITIONS = frozenset(
    {
        "previous_succeeded",
        "previous_failed",
        "text_visible",
        "text_not_visible",
        "element_visible",
    }
)

_NUMBER_PARAMETERS: dict[str, tuple[str, ...]] = {
    "click": ("x", "y"),
    "double_click": ("x", "y"),
    "right_click": ("x", "y"),
    "move_mouse": ("x", "y"),
    "drag": ("start_x", "start_y", "end_x", "end_y"),
    "scroll": ("x", "y", "dx", "dy"),
    "wait": ("seconds",),
}
_STRING_PARAMETERS: dict[str, tuple[str, ...]] = {
    "type_text": ("text",),
    "press_key": ("key",),
    "click_element": ("label",),
    "find_text": ("text",),
}
MAX_WAIT_SECONDS = 3600


class PlanValidationError(ValueError):
    """Raised when a task plan is unsupported or malformed."""


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


def _validate_parameters(step: TaskStep) -> None:
    parameters = step.parameters
    for name in _NUMBER_PARAMETERS.get(step.action, ()):
        if name not in parameters:
            raise PlanValidationError(f"{step.id}: {step.action} requires parameter {name}")
        if not _is_number(parameters[name]):
            raise PlanValidationError(f"{step.id}: parameter {name} must be a finite number")
    for name in _STRING_PARAMETERS.get(step.action, ()):
        if name not in parameters:
            raise PlanValidationError(f"{step.id}: {step.action} requires parameter {name}")
        if not isinstance(parameters[name], str):
            raise PlanValidationError(f"{step.id}: parameter {name} must be a string")
    if step.action == "wait":
        seconds = parameters["seconds"]
        if not 0 <= seconds <= MAX_WAIT_SECONDS:
            raise PlanValidationError(f"{step.id}: wait seconds must be from 0 to 3600")
    if step.action == "hotkey":
        keys = parameters.get("keys")
        if (
            not isinstance(keys, (list, tuple))
            or not keys
            or not all(isinstance(key, str) and key for key in keys)
        ):
            raise PlanValidationError(f"{step.id}: hotkey requires a non-empty list of key names")
    if step.action in {"find_element", "find_button", "find_input_field"}:
        label = parameters.get("label", "")
        if not isinstance(label, str):
            raise PlanValidationError(f"{step.id}: parameter label must be a string")
    if step.action == "verify" and step.verification is None:
        if not isinstance(parameters.get("kind"), str):
            raise PlanValidationError(f"{step.id}: verify requires a verification kind")
        try:
            Verification(
                kind=parameters["kind"],
                text=parameters.get("text"),
                element_type=parameters.get("element_type"),
                label=parameters.get("label"),
                timeout_seconds=parameters.get("timeout_seconds", 5),
                poll_seconds=parameters.get("poll_seconds", 0.25),
                confidence=parameters.get("confidence", 0.50),
            )
        except (TypeError, ValueError) as exc:
            raise PlanValidationError(f"{step.id}: invalid verification: {exc}") from exc


def _validate_step(step: TaskStep) -> None:
    if step.action not in SUPPORTED_ACTIONS:
        raise PlanValidationError(f"{step.id}: unsupported action: {step.action}")
    if not all(isinstance(dep, str) for dep in step.dependencies):
        raise PlanValidationError(f"{step.id}: dependencies must be step ID strings")
    if step.id in step.dependencies:
        raise PlanValidationError(f"{step.id}: step cannot depend on itself")
    if step.condition is not None:
        kind = step.condition.get("kind")
        if kind not in CONDITIONS:
            raise PlanValidationError(f"{step.id}: unsupported condition: {kind}")
        if kind in {"text_visible", "text_not_visible", "element_visible"} and not isinstance(
            step.condition.get("value"), str
        ):
            raise PlanValidationError(f"{step.id}: condition value must be a string")
        if kind in {"previous_succeeded", "previous_failed"}:
            ref = step.condition.get("step_id")
            if ref is not None and not isinstance(ref, str):
                raise PlanValidationError(f"{step.id}: condition step_id must be a string")
            if ref is None and not step.dependencies:
                raise PlanValidationError(
                    f"{step.id}: {kind} needs a step_id or at least one dependency"
                )
    if step.action in WRITE_ACTIONS and (step.allow_retry or step.max_retries != 0):
        raise PlanValidationError(
            f"{step.id}: retries are only permitted for read-only actions; "
            f"{step.action} may have side effects"
        )
    if step.max_retries > 0 and not step.allow_retry:
        raise PlanValidationError(f"{step.id}: max_retries requires allow_retry=true")
    _validate_parameters(step)


def validate_task(task: Task) -> None:
    """Validate a task's structure; raises :class:`PlanValidationError`."""
    if not isinstance(task.steps, list) or not task.steps:
        raise PlanValidationError("task plan must contain at least one step")
    if len(task.steps) > MAX_STEPS_PER_TASK:
        raise PlanValidationError(f"task plan exceeds {MAX_STEPS_PER_TASK} steps")
    if len(task.description) > MAX_DESCRIPTION_LENGTH:
        raise PlanValidationError("task description is too long")
    ids: set[str] = set()
    for step in task.steps:
        if not isinstance(step, TaskStep):
            raise PlanValidationError("each step must be a TaskStep")
        if step.id in ids:
            raise PlanValidationError(f"duplicate step ID: {step.id}")
        ids.add(step.id)
        _validate_step(step)
    for step in task.steps:
        for dependency in step.dependencies:
            if dependency not in ids:
                raise PlanValidationError(f"{step.id}: unknown dependency: {dependency}")
        if step.condition and "step_id" in step.condition:
            if step.condition["step_id"] not in ids:
                raise PlanValidationError(
                    f"{step.id}: condition references unknown step: {step.condition['step_id']}"
                )
    if has_cycle(task.steps):
        raise PlanValidationError("task plan contains a dependency cycle")


def has_cycle(steps: list[TaskStep]) -> bool:
    """Iterative cycle detection (no recursion limit issues)."""
    graph = {step.id: tuple(step.dependencies) for step in steps}
    state: dict[str, int] = {}  # 1 = in progress, 2 = done
    for root in graph:
        if state.get(root) == 2:
            continue
        stack: list[tuple[str, int]] = [(root, 0)]
        state[root] = 1
        while stack:
            node, index = stack.pop()
            dependencies = graph.get(node, ())
            if index < len(dependencies):
                stack.append((node, index + 1))
                child = dependencies[index]
                if child not in graph:
                    continue
                if state.get(child) == 1:
                    return True
                if state.get(child) is None:
                    state[child] = 1
                    stack.append((child, 0))
            else:
                state[node] = 2
    return False


def validate_resumable(task: Task) -> None:
    """Check that a paused task's recorded state is safe to continue."""
    validate_task(task)
    states = {step.id: step.state.value for step in task.steps}
    for step in task.steps:
        if step.state.value == "running":
            raise PlanValidationError(
                f"{step.id}: step was running with unknown outcome; refusing to continue"
            )
        if step.state.value in {"succeeded", "failed", "skipped", "cancelled"}:
            continue
        for dependency in step.dependencies:
            if states[dependency] in {"failed", "cancelled"}:
                raise PlanValidationError(
                    f"{step.id}: dependency {dependency} is {states[dependency]}"
                )
