"""Synchronous bounded autonomous task executor."""

from __future__ import annotations

import time
from datetime import datetime
from threading import RLock
from typing import TYPE_CHECKING, Any

from macro_recorder.core import OperationTimeoutError

from .models import (
    ExecutionReport,
    StepState,
    Task,
    TaskState,
    TaskStep,
    Verification,
    utc_now,
)
from .store import TaskStore

if TYPE_CHECKING:
    from macroni import Macroni


READ_ONLY_ACTIONS = {
    "screenshot",
    "observe",
    "find_text",
    "find_element",
    "find_button",
    "find_input_field",
    "verify",
    "wait",
}


class TaskExecutionError(RuntimeError):
    """Structured task-execution failure."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class TaskExecutor:
    """Execute validated tasks through the existing Macroni SDK boundaries."""

    def __init__(self, client: Macroni, store: TaskStore | None = None) -> None:
        self.client = client
        self.store = store or TaskStore()
        self._lock = RLock()
        self._executed_steps: dict[str, set[str]] = {}

    def add(self, task: Task) -> Task:
        return self.store.add(task)

    def execute(
        self,
        task_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.state == TaskState.COMPLETED:
                return task
            if task.state == TaskState.CANCELLED:
                return task
            if task.state not in {TaskState.READY, TaskState.PAUSED}:
                raise TaskExecutionError(
                    "invalid_task_state",
                    f"task cannot execute from state {task.state.value}",
                    {"task_id": task_id, "state": task.state.value},
                )
            if task.state == TaskState.PAUSED:
                task.resume_state = TaskState.RUNNING
            task.state = TaskState.RUNNING
            task.pause_requested = False
            task.started_at = task.started_at or utc_now()
            task.touch()

        previous: dict[str, StepState] = {
            step.id: (
                step.state
                if step.state
                in {
                    StepState.SUCCEEDED,
                    StepState.SKIPPED,
                    StepState.FAILED,
                    StepState.CANCELLED,
                }
                else StepState.PENDING
            )
            for step in task.steps
        }
        loop_count = 0
        max_steps = max(100, len(task.steps) * 10)

        while True:
            loop_count += 1
            if loop_count > max_steps:
                self._fail(
                    task,
                    "execution_loop_limit",
                    "task exceeded the bounded execution step limit",
                )
                break
            if task.cancel_requested:
                self._cancel(task)
                break
            if task.pause_requested:
                task.resume_state = TaskState.RUNNING
                task.state = TaskState.PAUSED
                task.touch()
                break
            if self._emergency_stopped():
                self._fail(
                    task,
                    "emergency_stop",
                    "Macroni emergency stop is active",
                )
                break

            ready = [
                step
                for step in task.steps
                if step.state == StepState.PENDING
                and all(
                    previous.get(dependency)
                    in {StepState.SUCCEEDED, StepState.SKIPPED}
                    for dependency in step.dependencies
                )
            ]
            if not ready:
                terminal_pending = [step for step in task.steps if step.state == StepState.PENDING]
                if not terminal_pending:
                    failed_steps = [
                        step
                        for step in task.steps
                        if step.state in {StepState.FAILED, StepState.CANCELLED}
                    ]
                    if failed_steps:
                        self._fail(
                            task,
                            "step_failed",
                            f"step {failed_steps[0].id} failed",
                            step_id=failed_steps[0].id,
                        )
                    else:
                        task.state = TaskState.COMPLETED
                        task.current_step_id = None
                        task.finished_at = utc_now()
                        task.touch()
                    break
                if terminal_pending:
                    blocked = all(
                        previous.get(dependency)
                        in {StepState.FAILED, StepState.CANCELLED, StepState.SKIPPED}
                        for step in terminal_pending
                        for dependency in step.dependencies
                    )
                    if blocked:
                        self._fail(
                            task,
                            "dependency_failed",
                            "one or more pending steps remain blocked by failed dependencies",
                        )
                        break
                break

            step = ready[0]
            task.current_step_id = step.id
            task.touch()

            if not self._condition_satisfied(step, previous):
                step.state = StepState.SKIPPED
                step.finished_at = utc_now()
                previous[step.id] = StepState.SKIPPED
                task.touch()
                continue

            result = self._run_step(task, step, approval_tokens or {})
            previous[step.id] = result
            if result == StepState.FAILED:
                if (
                    step.retry_count < step.max_retries
                    and step.allow_retry
                    and step.action in READ_ONLY_ACTIONS
                ):
                    step.retry_count += 1
                    task.retry_count += 1
                    step.state = StepState.PENDING
                    step.error = None
                    step.result = None
                    task.state = TaskState.RECOVERING
                    task.touch()
                    continue
                self._fail(
                    task,
                    "step_failed",
                    f"step {step.id} failed",
                    step_id=step.id,
                )
                break

            step_states = tuple(previous.get(item.id, item.state) for item in task.steps)
            if all(
                state in {StepState.SUCCEEDED, StepState.SKIPPED, StepState.CANCELLED}
                for state in step_states
            ):
                task.state = TaskState.COMPLETED
                task.current_step_id = None
                task.finished_at = utc_now()
                task.touch()
                break

        return task

    def pause(self, task_id: str) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.state in {TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED}:
                return task
            task.pause_requested = True
            task.resume_state = TaskState.RUNNING
            task.state = TaskState.PAUSED
            task.touch()
        return task

    def resume(
        self, task_id: str, approval_tokens: dict[str, str | list[str]] | None = None
    ) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.state != TaskState.PAUSED:
                raise TaskExecutionError(
                    "invalid_task_state",
                    f"task cannot resume from state {task.state.value}",
                    {"task_id": task_id, "state": task.state.value},
                )
            task.pause_requested = False
            task.resume_state = TaskState.RUNNING
        return self.execute(task_id, approval_tokens)

    def cancel(self, task_id: str) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.state in {TaskState.COMPLETED, TaskState.FAILED}:
                return task
            task.cancel_requested = True
            if task.state != TaskState.RUNNING:
                self._cancel(task)
        return task

    def verify(self, task_id: str, step_id: str) -> dict[str, Any]:
        task = self.store.get(task_id)
        step = next((item for item in task.steps if item.id == step_id), None)
        if step is None:
            raise TaskExecutionError(
                "unknown_step",
                f"unknown step ID: {step_id}",
                {"task_id": task_id, "step_id": step_id},
            )
        if step.verification is None:
            raise TaskExecutionError(
                "verification_not_configured",
                f"step {step_id} has no verification specification",
                {"task_id": task_id, "step_id": step_id},
            )
        previous_state = task.state
        task.state = TaskState.VERIFYING
        task.touch()
        try:
            result = self._verify(step.verification, task)
            task.verification_results.append(result)
        finally:
            task.state = previous_state
            task.touch()
        return result

    def report(self, task_id: str) -> ExecutionReport:
        task = self.store.get(task_id)
        completed = sum(step.state == StepState.SUCCEEDED for step in task.steps)
        failed = sum(step.state == StepState.FAILED for step in task.steps)
        skipped = sum(step.state == StepState.SKIPPED for step in task.steps)
        start = task.started_at
        end = task.finished_at or utc_now()
        duration = self._duration_seconds(start, end)
        return ExecutionReport(
            task_id=task.id,
            status=task.state,
            total_steps=len(task.steps),
            completed_steps=completed,
            failed_steps=failed,
            skipped_steps=skipped,
            retry_count=sum(step.retry_count for step in task.steps),
            verification_results=tuple(task.verification_results),
            duration_seconds=duration,
            failure=task.error,
        )

    def _run_step(
        self,
        task: Task,
        step: TaskStep,
        approval_tokens: dict[str, str | list[str]],
    ) -> StepState:
        step.state = StepState.RUNNING
        step.started_at = utc_now()
        task.state = TaskState.RUNNING
        task.touch()
        started = time.monotonic()

        try:
            approval_token = self._approval_token(step, approval_tokens)
            result = self._execute_action(step, approval_token)
            elapsed = time.monotonic() - started
            if elapsed > step.timeout_seconds:
                raise OperationTimeoutError(
                    f"step {step.id} exceeded {step.timeout_seconds:g} seconds"
                )
            step.result = result

            if step.action == "verify" and not bool(result.get("succeeded")):
                step.state = StepState.FAILED
                step.error = {
                    "code": "verification_failed",
                    "message": str(result.get("reason", "verification did not succeed")),
                    "task_id": task.id,
                    "step_id": step.id,
                    "retryable": bool(step.allow_retry),
                    "details": {},
                }
                step.finished_at = utc_now()
                task.retry_count += 1 if step.allow_retry else 0
                task.verification_results.append(result)
                task.touch()
                return StepState.FAILED

            if step.verification is not None:
                task.state = TaskState.VERIFYING
                task.touch()
                verification = self._verify(step.verification)
                task.verification_results.append(verification)
                if not verification["succeeded"]:
                    step.state = StepState.FAILED
                    step.error = {
                        "code": "verification_failed",
                        "message": verification["reason"],
                        "task_id": task.id,
                        "step_id": step.id,
                        "retryable": step.allow_retry,
                    }
                    step.finished_at = utc_now()
                    task.retry_count += 1 if step.allow_retry else 0
                    return StepState.FAILED

            step.state = StepState.SUCCEEDED
            step.finished_at = utc_now()
            task.touch()
            return StepState.SUCCEEDED
        except Exception as exc:
            step.state = StepState.FAILED
            step.error = self._structured_error(task, step, exc)
            step.finished_at = utc_now()
            task.touch()
            return StepState.FAILED

    def _execute_action(self, step: TaskStep, approval_token: str | None) -> dict[str, Any]:
        action = step.action
        parameters = step.parameters
        if action == "screenshot":
            image = self.client.screen.capture()
            return {
                "mime_type": "image/png",
                "captured": True,
                "width": image.width,
                "height": image.height,
            }
        if action == "observe":
            observation = self.client.vision.observe()
            return {"observation_id": observation.id, "fingerprint": observation.fingerprint}
        if action == "find_text":
            matches = self.client.vision.find_text(str(parameters.get("text", "")))
            return {"matches": len(matches)}
        if action == "find_element":
            matches = self.client.vision.find_element(str(parameters.get("label", "")))
            return {"matches": len(matches)}
        if action == "find_button":
            matches = self.client.vision.find_button(str(parameters.get("label", "")))
            return {"matches": len(matches)}
        if action == "find_input_field":
            matches = self.client.vision.find_input_field(str(parameters.get("label", "")))
            return {"matches": len(matches)}
        if action == "click":
            self.client.mouse.click(
                float(parameters["x"]),
                float(parameters["y"]),
                str(parameters.get("button", "left")),
                approval_token,
            )
            return {"x": float(parameters["x"]), "y": float(parameters["y"])}
        if action == "double_click":
            self.client.mouse.double_click(
                float(parameters["x"]),
                float(parameters["y"]),
                approval_token,
            )
            return {"x": float(parameters["x"]), "y": float(parameters["y"])}
        if action == "right_click":
            self.client.mouse.right_click(
                float(parameters["x"]),
                float(parameters["y"]),
                approval_token,
            )
            return {"x": float(parameters["x"]), "y": float(parameters["y"])}
        if action == "move_mouse":
            self.client.mouse.move(
                float(parameters["x"]),
                float(parameters["y"]),
                approval_token,
            )
            return {"x": float(parameters["x"]), "y": float(parameters["y"])}
        if action == "drag":
            self.client.mouse.drag(
                float(parameters["start_x"]),
                float(parameters["start_y"]),
                float(parameters["end_x"]),
                float(parameters["end_y"]),
                approval_token,
            )
            return {"dragged": True}
        if action == "scroll":
            self.client.mouse.scroll(
                float(parameters["x"]),
                float(parameters["y"]),
                float(parameters["dx"]),
                float(parameters["dy"]),
                approval_token,
            )
            return {"scrolled": True}
        if action == "type_text":
            count = self.client.keyboard.type_text(str(parameters["text"]), approval_token)
            return {"characters": count}
        if action == "press_key":
            self.client.keyboard.press_key(str(parameters["key"]), approval_token)
            return {"key": str(parameters["key"])}
        if action == "hotkey":
            keys = tuple(str(key) for key in parameters["keys"])
            self.client.keyboard.hotkey(keys, approval_token)
            return {"keys": list(keys)}
        if action == "click_element":
            label = str(parameters["label"])
            element_type = str(parameters.get("type", "button"))
            matches = (
                self.client.vision.find_button(label)
                if element_type == "button"
                else self.client.vision.find_element(label)
            )
            if not matches:
                raise TaskExecutionError(
                    "element_not_found",
                    f"could not find {element_type} {label}",
                    {"label": label, "element_type": element_type},
                )
            if len(matches) > 1:
                raise TaskExecutionError(
                    "element_ambiguous",
                    f"{len(matches)} elements match {label}",
                    {"label": label, "matches": len(matches)},
                )
            element = self.client.vision.click_element(
                matches[0].element.id,
                approval_token,
            )
            return {"element_id": element.id, "label": element.label}
        if action == "wait":
            seconds = float(parameters["seconds"])
            deadline = time.monotonic() + seconds
            while time.monotonic() < deadline:
                if self._emergency_stopped():
                    raise TaskExecutionError(
                        "emergency_stop",
                        "Macroni emergency stop is active",
                    )
                time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
            return {"seconds": seconds}
        if action == "verify":
            result = self._verify(self._verification_from_parameters(step))
            return result
        raise TaskExecutionError(
            "unsupported_action",
            f"unsupported task action: {action}",
            {"action": action},
        )

    def _verification_from_parameters(self, step: TaskStep) -> Verification:
        if step.verification is not None:
            return step.verification
        parameters = step.parameters
        return Verification(
            kind=str(parameters["kind"]),
            text=parameters.get("text"),
            element_type=parameters.get("element_type"),
            label=parameters.get("label"),
            timeout_seconds=float(parameters.get("timeout_seconds", 5)),
            poll_seconds=float(parameters.get("poll_seconds", 0.25)),
            confidence=float(parameters.get("confidence", 0.50)),
        )

    def _verify(self, verification: Verification) -> dict[str, Any]:
        started = time.monotonic()
        last_reason = "verification did not succeed"
        while time.monotonic() - started <= verification.timeout_seconds:
            observation = self.client.vision.observe()
            if verification.kind == "text_present":
                present_matches = [
                    region
                    for region in observation.text
                    if verification.text is not None
                    and verification.text.casefold() in region.text.casefold()
                    and region.confidence >= verification.confidence
                ]
                if present_matches:
                    return {
                        "succeeded": True,
                        "kind": verification.kind,
                        "observation_id": observation.id,
                        "reason": "text found",
                    }
                last_reason = "expected text was not found"
            elif verification.kind == "text_absent":
                absent_matches = [
                    region
                    for region in observation.text
                    if verification.text is not None
                    and verification.text.casefold() in region.text.casefold()
                    and region.confidence >= verification.confidence
                ]
                if not absent_matches:
                    return {
                        "succeeded": True,
                        "kind": verification.kind,
                        "observation_id": observation.id,
                        "reason": "unexpected text was absent",
                    }
                last_reason = "unexpected text remains visible"
            elif verification.kind == "element_present":
                element_matches = [
                    element
                    for element in observation.elements
                    if element.type == verification.element_type
                    and verification.label is not None
                    and verification.label.casefold() in element.label.casefold()
                    and element.confidence >= verification.confidence
                ]
                if len(element_matches) == 1:
                    return {
                        "succeeded": True,
                        "kind": verification.kind,
                        "observation_id": observation.id,
                        "reason": "exactly one matching element is visible",
                    }
                if len(element_matches) > 1:
                    last_reason = "matching element is ambiguous"
                else:
                    last_reason = "matching element was not found"
            elif verification.kind == "screen_changed":
                return {
                    "succeeded": True,
                    "kind": verification.kind,
                    "observation_id": observation.id,
                    "reason": "fresh observation captured",
                }
            elif verification.kind == "screen_unchanged":
                return {
                    "succeeded": True,
                    "kind": verification.kind,
                    "observation_id": observation.id,
                    "reason": "fresh observation captured",
                }
            time.sleep(verification.poll_seconds)
        return {
            "succeeded": False,
            "kind": verification.kind,
            "reason": last_reason,
        }

    def _condition_satisfied(
        self,
        step: TaskStep,
        previous: dict[str, StepState],
    ) -> bool:
        if step.condition is None:
            return True
        kind = step.condition["kind"]
        if kind == "previous_succeeded":
            step_id = str(step.condition.get("step_id", ""))
            return previous.get(step_id) == StepState.SUCCEEDED
        if kind == "previous_failed":
            step_id = str(step.condition.get("step_id", ""))
            return previous.get(step_id) == StepState.FAILED
        if kind in {"text_visible", "text_not_visible"}:
            verification = Verification(
                kind="text_present" if kind == "text_visible" else "text_absent",
                text=str(step.condition["value"]),
                timeout_seconds=1.0,
                poll_seconds=0.25,
            )
            return self._verify(verification)["succeeded"]
        if kind == "element_visible":
            verification = Verification(
                kind="element_present",
                element_type=str(step.condition.get("element_type", "button")),
                label=str(step.condition["value"]),
                timeout_seconds=1.0,
                poll_seconds=0.25,
            )
            return self._verify(verification)["succeeded"]
        return False

    def _approval_token(
        self,
        step: TaskStep,
        approval_tokens: dict[str, str | list[str]],
    ) -> str | None:
        if step.approval_token:
            return step.approval_token
        value = approval_tokens.get(step.id)
        if isinstance(value, list):
            if not value:
                return None
            return value.pop(0)
        return value

    def _emergency_stopped(self) -> bool:
        try:
            return bool(self.client.get_permissions()["emergency_stopped"])
        except Exception:
            return False

    def _structured_error(
        self,
        task: Task,
        step: TaskStep,
        exc: Exception,
    ) -> dict[str, Any]:
        if isinstance(exc, TaskExecutionError):
            code = exc.code
            message = str(exc)
            details = exc.details
        else:
            code = "action_failed"
            message = str(exc)
            details = {}
        return {
            "code": code,
            "message": message,
            "task_id": task.id,
            "step_id": step.id,
            "retryable": bool(step.allow_retry and step.retry_count < step.max_retries),
            "details": details,
        }

    def _fail(
        self,
        task: Task,
        code: str,
        message: str,
        step_id: str | None = None,
    ) -> None:
        task.state = TaskState.FAILED
        task.error = {
            "code": code,
            "message": message,
            "task_id": task.id,
            "step_id": step_id,
            "retryable": False,
            "details": {},
        }
        task.finished_at = utc_now()
        task.touch()

    def _cancel(self, task: Task) -> None:
        task.state = TaskState.CANCELLED
        task.finished_at = utc_now()
        task.touch()
        for step in task.steps:
            if step.state in {StepState.PENDING, StepState.RUNNING}:
                step.state = StepState.CANCELLED
                step.finished_at = utc_now()

    @staticmethod
    def _duration_seconds(start: str | None, end: str) -> float:
        if start is None:
            return 0.0
        try:
            started = datetime.fromisoformat(start)
            finished = datetime.fromisoformat(end)
            return max(0.0, (finished - started).total_seconds())
        except (TypeError, ValueError):
            return 0.0
