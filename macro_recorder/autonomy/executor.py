"""Synchronous bounded autonomous task executor."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from datetime import datetime
from threading import RLock
from typing import TYPE_CHECKING, Any

from macro_recorder.core import OperationCancelledError, OperationTimeoutError
from macro_recorder.security import PermissionDeniedError

from .models import (
    MAX_RETRY_HISTORY,
    ExecutionReport,
    StepState,
    Task,
    TaskState,
    TaskStep,
    Verification,
    utc_now,
)
from .store import TaskStore
from .validation import (
    READ_ONLY_ACTIONS,
    WRITE_ACTIONS,
    PlanValidationError,
    validate_resumable,
    validate_task,
)

if TYPE_CHECKING:
    from macroni import Macroni

_logger = logging.getLogger("macroni.autonomy")

CHANGE_KINDS = frozenset({"screen_changed", "screen_unchanged"})
_SETTLED_STEP_STATES = {StepState.SUCCEEDED, StepState.SKIPPED}

__all__ = ["READ_ONLY_ACTIONS", "TaskExecutionError", "TaskExecutor"]


class TaskExecutionError(RuntimeError):
    """Structured task-execution failure."""

    def __init__(self, code: str, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.details = details or {}


class TaskExecutor:
    """Execute validated tasks through the existing Macroni SDK boundaries.

    All side effects go through ``client`` (the SDK), so the security engine, approval
    tokens and emergency stop apply to every action. Execution is synchronous and
    cooperative: pause and cancel take effect between steps, never in the middle of a
    native call.
    """

    def __init__(self, client: Macroni, store: TaskStore | None = None) -> None:
        self.client = client
        self.store = store if store is not None else TaskStore()
        self._lock = RLock()
        self._active: set[str] = set()
        self._listeners: list[Callable[[Task], None]] = []

    # ------------------------------------------------------------------ listeners

    def add_listener(self, listener: Callable[[Task], None]) -> None:
        """Register a callback invoked after each step and state transition."""
        with self._lock:
            if listener not in self._listeners:
                self._listeners.append(listener)

    def remove_listener(self, listener: Callable[[Task], None]) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def _notify(self, task: Task) -> None:
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(task)
            except Exception:  # listeners must never break execution
                _logger.exception("task listener failed for %s", task.id)

    def is_active(self, task_id: str) -> bool:
        with self._lock:
            return task_id in self._active

    # --------------------------------------------------------------------- public

    def add(self, task: Task) -> Task:
        if task.steps:
            validate_task(task)
        return self.store.add(task)

    def execute(
        self,
        task_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.id in self._active:
                raise TaskExecutionError(
                    "task_already_running",
                    f"task {task_id} is already executing",
                    {"task_id": task_id},
                )
            if task.state in {TaskState.COMPLETED, TaskState.CANCELLED}:
                return task
            if task.state not in {TaskState.READY, TaskState.PAUSED}:
                raise TaskExecutionError(
                    "invalid_task_state",
                    f"task cannot execute from state {task.state.value}",
                    {"task_id": task_id, "state": task.state.value},
                )
            try:
                if task.state == TaskState.PAUSED:
                    validate_resumable(task)
                else:
                    validate_task(task)
            except PlanValidationError as exc:
                raise TaskExecutionError("invalid_plan", str(exc), {"task_id": task_id}) from exc
            self._active.add(task.id)
            task.state = TaskState.RUNNING
            task.pause_requested = False
            task.resume_state = TaskState.RUNNING
            task.started_at = task.started_at or utc_now()
            task.touch()

        tokens = {
            key: list(value) if isinstance(value, list) else value
            for key, value in (approval_tokens or {}).items()
        }
        try:
            self._notify(task)
            self._run_loop(task, tokens)
        except Exception as exc:
            # Never leave a task RUNNING after an unexpected engine error.
            _logger.exception("unexpected executor error for %s", task.id)
            self._fail(task, "executor_error", f"unexpected executor error: {exc}")
        finally:
            with self._lock:
                self._active.discard(task.id)
            self._notify(task)
        return task

    def pause(self, task_id: str) -> Task:
        """Request a pause. An executing task pauses at the next step boundary."""
        task = self.store.get(task_id)
        with self._lock:
            if task.is_terminal:
                return task
            if task.id in self._active:
                task.pause_requested = True
            elif task.state in {TaskState.READY, TaskState.PAUSED}:
                task.pause_requested = True
                task.state = TaskState.PAUSED
                task.touch()
            else:
                raise TaskExecutionError(
                    "invalid_task_state",
                    f"task cannot pause from state {task.state.value}",
                    {"task_id": task_id, "state": task.state.value},
                )
        self._notify(task)
        return task

    def resume(
        self, task_id: str, approval_tokens: dict[str, str | list[str]] | None = None
    ) -> Task:
        task = self.store.get(task_id)
        with self._lock:
            if task.id in self._active:
                raise TaskExecutionError(
                    "task_already_running",
                    f"task {task_id} is still executing; it pauses at the next step boundary",
                    {"task_id": task_id},
                )
            if task.state != TaskState.PAUSED:
                raise TaskExecutionError(
                    "invalid_task_state",
                    f"task cannot resume from state {task.state.value}",
                    {"task_id": task_id, "state": task.state.value},
                )
        return self.execute(task_id, approval_tokens)

    def cancel(self, task_id: str) -> Task:
        """Cancel a task. An executing task stops at the next step boundary."""
        task = self.store.get(task_id)
        with self._lock:
            if task.is_terminal:
                return task
            task.cancel_requested = True
            if task.id not in self._active:
                self._cancel(task)
        self._notify(task)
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
        if self.is_active(task_id):
            raise TaskExecutionError(
                "task_already_running",
                "cannot verify a step while its task is executing",
                {"task_id": task_id},
            )
        result = self._verify(step.verification, step.baseline_fingerprint)
        result["step_id"] = step.id
        task.add_verification_result(result)
        task.touch()
        self._notify(task)
        return result

    def report(self, task_id: str) -> ExecutionReport:
        task = self.store.get(task_id)
        completed = sum(step.state == StepState.SUCCEEDED for step in task.steps)
        failed = sum(step.state == StepState.FAILED for step in task.steps)
        skipped = sum(step.state == StepState.SKIPPED for step in task.steps)
        end = task.finished_at or utc_now()
        return ExecutionReport(
            task_id=task.id,
            status=task.state,
            total_steps=len(task.steps),
            completed_steps=completed,
            failed_steps=failed,
            skipped_steps=skipped,
            retry_count=sum(step.retry_count for step in task.steps),
            verification_results=tuple(task.verification_results),
            duration_seconds=self._duration_seconds(task.started_at, end),
            failure=task.error,
        )

    # ----------------------------------------------------------------------- loop

    def _run_loop(self, task: Task, tokens: dict[str, str | list[str]]) -> None:
        by_id = {step.id: step for step in task.steps}
        iterations = 0
        max_iterations = max(100, len(task.steps) * 10)

        while True:
            iterations += 1
            if iterations > max_iterations:
                self._fail(
                    task, "execution_loop_limit", "task exceeded the bounded execution step limit"
                )
                return
            if task.cancel_requested:
                self._cancel(task)
                return
            if task.pause_requested:
                task.state = TaskState.PAUSED
                task.resume_state = TaskState.RUNNING
                task.current_step_id = None
                task.touch()
                return
            if self._emergency_stopped():
                self._fail(task, "emergency_stop", "Macroni emergency stop is active")
                self._cancel_pending(task)
                return
            task.state = TaskState.RUNNING

            pending = [step for step in task.steps if step.state == StepState.PENDING]
            if not pending:
                self._finish(task)
                return
            ready = [
                step
                for step in pending
                if all(by_id[dep].state in _SETTLED_STEP_STATES for dep in step.dependencies)
            ]
            if not ready:
                self._fail(
                    task,
                    "dependency_failed",
                    "one or more pending steps remain blocked by failed dependencies",
                )
                return

            step = ready[0]
            task.current_step_id = step.id
            task.touch()

            try:
                satisfied = self._condition_satisfied(step, by_id)
            except TaskExecutionError as exc:
                step.state = StepState.FAILED
                step.error = self._structured_error(task, step, exc)
                step.finished_at = utc_now()
                self._fail(task, exc.code, str(exc), step_id=step.id)
                return
            if not satisfied:
                step.state = StepState.SKIPPED
                step.finished_at = utc_now()
                task.touch()
                self._notify(task)
                continue

            result = self._run_step(task, step, tokens)
            self._notify(task)
            if result == StepState.FAILED:
                if self._may_retry(step):
                    self._record_retry(task, step)
                    continue
                self._fail(task, "step_failed", f"step {step.id} failed", step_id=step.id)
                return

    def _finish(self, task: Task) -> None:
        failed = [s for s in task.steps if s.state in {StepState.FAILED, StepState.CANCELLED}]
        if failed:
            self._fail(task, "step_failed", f"step {failed[0].id} failed", step_id=failed[0].id)
            return
        task.state = TaskState.COMPLETED
        task.current_step_id = None
        task.pause_requested = False
        task.finished_at = utc_now()
        task.touch()

    # -------------------------------------------------------------------- retries

    @staticmethod
    def _may_retry(step: TaskStep) -> bool:
        """Retry only explicitly opted-in, read-only steps within their budget."""
        if step.action not in READ_ONLY_ACTIONS or step.action in WRITE_ACTIONS:
            return False
        if not step.allow_retry or step.retry_count >= step.max_retries:
            return False
        error = step.error or {}
        details = error.get("details") or {}
        if error.get("code") == "emergency_stop" or details.get("security"):
            return False  # recovery must never retry through a security denial
        return True

    def _record_retry(self, task: Task, step: TaskStep) -> None:
        error = step.error or {}
        step.retry_count += 1
        task.retry_count += 1
        step.retry_history.append(
            {
                "attempt": step.retry_count,
                "reason_code": error.get("code"),
                "reason": error.get("message"),
                "at": utc_now(),
            }
        )
        del step.retry_history[:-MAX_RETRY_HISTORY]
        step.state = StepState.PENDING
        step.error = None
        step.result = None
        step.finished_at = None
        task.state = TaskState.RECOVERING
        task.touch()

    # ----------------------------------------------------------------------- step

    def _verification_spec(self, step: TaskStep) -> Verification | None:
        if step.verification is not None:
            return step.verification
        if step.action == "verify":
            return self._verification_from_parameters(step)
        return None

    def _run_step(
        self,
        task: Task,
        step: TaskStep,
        approval_tokens: dict[str, str | list[str]],
    ) -> StepState:
        step.state = StepState.RUNNING
        step.started_at = utc_now()
        step.baseline_fingerprint = None
        task.state = TaskState.RUNNING
        task.touch()
        started = time.monotonic()

        try:
            spec = self._verification_spec(step)
            if spec is not None and spec.kind in CHANGE_KINDS:
                # Capture the "before" evidence prior to any side effect.
                try:
                    step.baseline_fingerprint = self.client.vision.observe().fingerprint
                except Exception as exc:
                    raise TaskExecutionError(
                        "verification_unavailable",
                        f"cannot capture baseline observation: {exc}",
                    ) from exc

            approval_token = self._approval_token(step, approval_tokens)
            result = self._execute_action(step, approval_token)
            step.result = result
            elapsed = time.monotonic() - started
            if elapsed > step.timeout_seconds:
                raise TaskExecutionError(
                    "step_timeout",
                    f"step {step.id} exceeded {step.timeout_seconds:g} seconds",
                    {
                        "side_effect_may_have_occurred": step.action in WRITE_ACTIONS,
                    },
                )

            if step.action == "verify":
                result["step_id"] = step.id
                task.add_verification_result(result)
                if not result.get("succeeded"):
                    return self._fail_step(task, step, result)
            elif step.verification is not None:
                task.state = TaskState.VERIFYING
                task.touch()
                verification = self._verify(step.verification, step.baseline_fingerprint)
                verification["step_id"] = step.id
                task.add_verification_result(verification)
                if not verification["succeeded"]:
                    return self._fail_step(task, step, verification)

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

    def _fail_step(self, task: Task, step: TaskStep, verification: dict[str, Any]) -> StepState:
        outcome = str(verification.get("outcome", "failed"))
        step.state = StepState.FAILED
        step.error = {
            "code": f"verification_{'failed' if outcome == 'failed' else outcome}",
            "message": str(verification.get("reason", "verification did not succeed")),
            "task_id": task.id,
            "step_id": step.id,
            "retryable": bool(step.allow_retry and step.retry_count < step.max_retries),
            "details": {"outcome": outcome},
        }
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
            result = self._verify(
                self._verification_from_parameters(step), step.baseline_fingerprint
            )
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

    def _verify(
        self, verification: Verification, baseline_fingerprint: str | None = None
    ) -> dict[str, Any]:
        """Evaluate a verification against fresh observations.

        The result always carries ``outcome``: ``success``, ``failed``, ``timeout`` or
        ``unavailable``. Success is reported only when fresh evidence supports it.
        """
        kind = verification.kind

        def result(outcome: str, reason: str, observation: Any | None = None) -> dict[str, Any]:
            data: dict[str, Any] = {
                "succeeded": outcome == "success",
                "outcome": outcome,
                "kind": kind,
                "reason": reason,
            }
            if observation is not None:
                data["observation_id"] = observation.id
            return data

        if kind in CHANGE_KINDS and baseline_fingerprint is None:
            return result("unavailable", "no baseline observation was recorded for comparison")

        started = time.monotonic()
        last_reason = "verification did not succeed"
        last_outcome = "timeout"
        while True:
            try:
                observation = self.client.vision.observe()
            except Exception as exc:
                return result("unavailable", f"vision provider unavailable: {exc}")

            if kind == "text_present":
                found = any(
                    verification.text is not None
                    and verification.text.casefold() in region.text.casefold()
                    and region.confidence >= verification.confidence
                    for region in observation.text
                )
                if found:
                    return result("success", "text found", observation)
                last_reason, last_outcome = "expected text was not found", "timeout"
            elif kind == "text_absent":
                present = any(
                    verification.text is not None
                    and verification.text.casefold() in region.text.casefold()
                    and region.confidence >= verification.confidence
                    for region in observation.text
                )
                if not present:
                    return result("success", "unexpected text was absent", observation)
                last_reason, last_outcome = "unexpected text remains visible", "timeout"
            elif kind == "element_present":
                matches = [
                    element
                    for element in observation.elements
                    if element.type == verification.element_type
                    and verification.label is not None
                    and verification.label.casefold() in element.label.casefold()
                    and element.confidence >= verification.confidence
                ]
                if len(matches) == 1:
                    return result("success", "exactly one matching element is visible", observation)
                if len(matches) > 1:
                    last_reason, last_outcome = "matching element is ambiguous", "failed"
                else:
                    last_reason, last_outcome = "matching element was not found", "timeout"
            elif kind == "screen_changed":
                if observation.fingerprint != baseline_fingerprint:
                    return result("success", "screen differs from the baseline", observation)
                last_reason, last_outcome = "screen did not change", "timeout"
            elif kind == "screen_unchanged":
                if observation.fingerprint != baseline_fingerprint:
                    return result("failed", "screen changed from the baseline", observation)
                # Unchanged only counts once the screen stayed identical for the window.
                if time.monotonic() - started >= verification.timeout_seconds:
                    return result("success", "screen stayed identical to the baseline", observation)
                last_reason, last_outcome = "waiting for stability window", "timeout"

            remaining = verification.timeout_seconds - (time.monotonic() - started)
            if remaining <= 0:
                return result(last_outcome, last_reason)
            time.sleep(min(verification.poll_seconds, remaining))

    def _condition_satisfied(self, step: TaskStep, by_id: dict[str, TaskStep]) -> bool:
        if step.condition is None:
            return True
        kind = step.condition["kind"]
        if kind in {"previous_succeeded", "previous_failed"}:
            ref_id = step.condition.get("step_id") or (
                step.dependencies[-1] if step.dependencies else ""
            )
            ref = by_id.get(str(ref_id))
            wanted = StepState.SUCCEEDED if kind == "previous_succeeded" else StepState.FAILED
            return ref is not None and ref.state == wanted
        if kind in {"text_visible", "text_not_visible"}:
            verification = Verification(
                kind="text_present" if kind == "text_visible" else "text_absent",
                text=str(step.condition["value"]),
                timeout_seconds=1.0,
                poll_seconds=0.25,
            )
        elif kind == "element_visible":
            verification = Verification(
                kind="element_present",
                element_type=str(step.condition.get("element_type", "button")),
                label=str(step.condition["value"]),
                timeout_seconds=1.0,
                poll_seconds=0.25,
            )
        else:
            return False
        outcome = self._verify(verification)
        if outcome["outcome"] == "unavailable":
            raise TaskExecutionError("condition_unavailable", str(outcome["reason"]))
        return bool(outcome["succeeded"])

    def _approval_token(
        self,
        step: TaskStep,
        approval_tokens: dict[str, str | list[str]],
    ) -> str | None:
        if step.approval_token:
            return step.approval_token
        value = approval_tokens.get(step.id)
        if isinstance(value, list):
            return value.pop(0) if value else None
        return value

    def _emergency_stopped(self) -> bool:
        """Fail closed: if the stop state cannot be read, treat it as stopped."""
        try:
            return bool(self.client.get_permissions()["emergency_stopped"])
        except Exception:
            _logger.exception("could not read emergency-stop state; failing closed")
            return True

    def _structured_error(
        self,
        task: Task,
        step: TaskStep,
        exc: Exception,
    ) -> dict[str, Any]:
        details: dict[str, Any]
        if isinstance(exc, TaskExecutionError):
            code, details = exc.code, dict(exc.details)
        elif isinstance(exc, OperationTimeoutError):
            code, details = "step_timeout", {}
        else:
            code, details = "action_failed", {}
        if isinstance(exc, (PermissionDeniedError, OperationCancelledError)):
            details["security"] = True
        return {
            "code": code,
            "message": str(exc),
            "task_id": task.id,
            "step_id": step.id,
            "retryable": bool(
                step.allow_retry
                and step.retry_count < step.max_retries
                and not details.get("security")
            ),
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
        task.pause_requested = False
        task.finished_at = utc_now()
        task.touch()

    def _cancel_pending(self, task: Task) -> None:
        for step in task.steps:
            if step.state in {StepState.PENDING, StepState.RUNNING}:
                step.state = StepState.CANCELLED
                step.finished_at = utc_now()

    def _cancel(self, task: Task) -> None:
        task.state = TaskState.CANCELLED
        task.pause_requested = False
        task.current_step_id = None
        task.finished_at = utc_now()
        task.touch()
        self._cancel_pending(task)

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
