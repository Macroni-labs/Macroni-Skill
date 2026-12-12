"""Regression tests for the seven Milestone 5 review blockers."""

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macro_recorder import PermissionDeniedError
from macro_recorder.autonomy import (
    PlanValidationError,
    StepState,
    Task,
    TaskExecutor,
    TaskPlanner,
    TaskState,
    TaskStep,
    TaskStore,
    TaskStoreFullError,
)
from macro_recorder.autonomy.executor import TaskExecutionError


class FakeVision:
    def __init__(self):
        self.fingerprints = ["a" * 64]
        self.calls = 0
        self.text = (SimpleNamespace(text="Ready", confidence=0.95),)
        self.fail = None

    def observe(self):
        if self.fail:
            raise self.fail
        index = min(self.calls, len(self.fingerprints) - 1)
        self.calls += 1
        return SimpleNamespace(
            id=f"obs_{self.calls}",
            fingerprint=self.fingerprints[index],
            text=self.text,
            elements=(),
        )

    def find_text(self, text):
        return ()

    find_element = find_button = find_input_field = find_text


class FakeClient:
    def __init__(self):
        self.vision = FakeVision()
        self.screen = SimpleNamespace(
            capture=Mock(return_value=SimpleNamespace(width=10, height=10))
        )
        self.mouse = SimpleNamespace(click=Mock())
        self.stopped = False

    def get_permissions(self):
        return {"emergency_stopped": self.stopped}


def build(max_tasks=1000):
    store = TaskStore(max_tasks=max_tasks)
    planner = TaskPlanner(store)
    client = FakeClient()
    return store, planner, client, TaskExecutor(client, store)


def make_task(planner, steps, description="t"):
    task = planner.create(description, steps)
    planner.plan(task)
    return task


def run_in_thread(executor, task_id):
    thread = threading.Thread(target=executor.execute, args=(task_id,))
    thread.start()
    return thread


class ResumeStateTests(unittest.TestCase):
    def test_pause_is_a_request_while_running_and_resume_does_not_repeat_side_effects(self):
        _, planner, client, executor = build()
        task = make_task(
            planner,
            [
                {"id": "shot", "action": "screenshot"},
                {"id": "pause_here", "action": "wait", "parameters": {"seconds": 0.3}},
                {"id": "after", "action": "observe"},
            ],
        )
        thread = run_in_thread(executor, task.id)
        time.sleep(0.1)
        paused = executor.pause(task.id)
        self.assertEqual(paused.state, TaskState.RUNNING)  # not PAUSED until the boundary
        self.assertTrue(paused.pause_requested)
        thread.join(5)
        self.assertEqual(task.state, TaskState.PAUSED)
        self.assertEqual(
            [step.state for step in task.steps],
            [StepState.SUCCEEDED, StepState.SUCCEEDED, StepState.PENDING],
        )
        executor.resume(task.id)
        self.assertEqual(task.state, TaskState.COMPLETED)
        self.assertEqual(client.screen.capture.call_count, 1)

    def test_second_execute_or_resume_while_running_is_rejected(self):
        _, planner, _, executor = build()
        task = make_task(planner, [{"id": "w", "action": "wait", "parameters": {"seconds": 0.3}}])
        thread = run_in_thread(executor, task.id)
        time.sleep(0.1)
        with self.assertRaises(TaskExecutionError) as caught:
            executor.execute(task.id)
        self.assertEqual(caught.exception.code, "task_already_running")
        with self.assertRaises(TaskExecutionError):
            executor.resume(task.id)
        thread.join(5)
        self.assertEqual(task.state, TaskState.COMPLETED)

    def test_resume_refuses_a_step_with_unknown_outcome(self):
        _, planner, _, executor = build()
        task = make_task(planner, [{"id": "a", "action": "observe"}])
        task.state = TaskState.PAUSED
        task.steps[0].state = StepState.RUNNING
        with self.assertRaises(TaskExecutionError) as caught:
            executor.resume(task.id)
        self.assertEqual(caught.exception.code, "invalid_plan")

    def test_resume_revalidates_dependencies(self):
        _, planner, _, executor = build()
        task = make_task(
            planner,
            [
                {"id": "a", "action": "observe"},
                {"id": "b", "action": "observe", "dependencies": ["a"]},
            ],
        )
        task.state = TaskState.PAUSED
        task.steps[0].state = StepState.FAILED
        with self.assertRaises(TaskExecutionError):
            executor.resume(task.id)


class VerificationTests(unittest.TestCase):
    def test_verify_method_returns_a_result_with_outcome(self):
        _, planner, _, executor = build()
        task = make_task(
            planner,
            [
                {
                    "id": "check",
                    "action": "observe",
                    "verification": {"kind": "text_present", "text": "Ready"},
                }
            ],
        )
        executor.execute(task.id)
        result = executor.verify(task.id, "check")
        self.assertTrue(result["succeeded"])
        self.assertEqual(result["outcome"], "success")
        self.assertEqual(result["step_id"], "check")

    def test_screen_changed_requires_a_different_fingerprint(self):
        _, planner, client, executor = build()
        client.vision.fingerprints = ["a" * 64]  # never changes
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {
                        "kind": "screen_changed",
                        "timeout_seconds": 0.05,
                        "poll_seconds": 0.01,
                    },
                }
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.verification_results[0]["outcome"], "timeout")

    def test_screen_changed_succeeds_when_fingerprint_changes(self):
        _, planner, client, executor = build()
        client.vision.fingerprints = ["a" * 64, "b" * 64]
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {"kind": "screen_changed", "timeout_seconds": 1},
                }
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.COMPLETED)
        self.assertEqual(task.verification_results[0]["outcome"], "success")

    def test_screen_unchanged_fails_if_screen_changes(self):
        _, planner, client, executor = build()
        client.vision.fingerprints = ["a" * 64, "b" * 64]
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {"kind": "screen_unchanged", "timeout_seconds": 0.2},
                }
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.verification_results[0]["outcome"], "failed")

    def test_provider_unavailable_is_distinct_from_failure(self):
        _, planner, client, executor = build()
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {"kind": "text_present", "text": "Ready"},
                }
            ],
        )
        client.vision.fail = RuntimeError("no screen access")
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.verification_results[0]["outcome"], "unavailable")
        self.assertEqual(task.steps[0].error["code"], "verification_unavailable")

    def test_missing_text_is_a_timeout_not_success(self):
        _, planner, client, executor = build()
        client.vision.text = ()
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {
                        "kind": "text_present",
                        "text": "Ready",
                        "timeout_seconds": 0.03,
                        "poll_seconds": 0.01,
                    },
                }
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.verification_results[0]["outcome"], "timeout")
        self.assertEqual(task.steps[0].error["code"], "verification_timeout")

    def test_unavailable_condition_fails_instead_of_silently_skipping(self):
        _, planner, client, executor = build()
        task = make_task(
            planner,
            [
                {
                    "id": "c",
                    "action": "observe",
                    "condition": {"kind": "text_visible", "value": "Ready"},
                }
            ],
        )
        client.vision.fail = RuntimeError("down")
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.error["code"], "condition_unavailable")


class CancellationTests(unittest.TestCase):
    def test_cancel_while_running_stops_before_next_step_and_keeps_history(self):
        _, planner, client, executor = build()
        task = make_task(
            planner,
            [
                {"id": "slow", "action": "wait", "parameters": {"seconds": 0.3}},
                {"id": "next", "action": "screenshot", "dependencies": ["slow"]},
            ],
        )
        thread = run_in_thread(executor, task.id)
        time.sleep(0.1)
        executor.cancel(task.id)
        thread.join(5)
        self.assertEqual(task.state, TaskState.CANCELLED)
        self.assertEqual(task.steps[0].state, StepState.SUCCEEDED)  # truthful: it finished
        self.assertEqual(task.steps[1].state, StepState.CANCELLED)
        client.screen.capture.assert_not_called()

    def test_cancelled_task_never_continues_or_resumes(self):
        _, planner, client, executor = build()
        task = make_task(planner, [{"id": "s", "action": "screenshot"}])
        executor.cancel(task.id)
        self.assertEqual(task.state, TaskState.CANCELLED)
        executor.execute(task.id)
        client.screen.capture.assert_not_called()
        with self.assertRaises(TaskExecutionError):
            executor.resume(task.id)
        self.assertEqual(task.steps[0].state, StepState.CANCELLED)


class RetryTests(unittest.TestCase):
    def test_write_actions_cannot_opt_into_retries(self):
        _, planner, _, _ = build()
        for extra in ({"allow_retry": True, "max_retries": 1}, {"max_retries": 1}):
            task = planner.create(
                "c",
                [{"id": "c", "action": "click", "parameters": {"x": 1, "y": 1}, **extra}],
            )
            with self.assertRaises(PlanValidationError):
                planner.plan(task)

    def test_read_only_retry_is_bounded_counted_once_and_records_reasons(self):
        _, planner, client, executor = build()
        client.vision.text = ()
        task = make_task(
            planner,
            [
                {
                    "id": "v",
                    "action": "verify",
                    "parameters": {
                        "kind": "text_present",
                        "text": "x",
                        "timeout_seconds": 0.01,
                        "poll_seconds": 0.01,
                    },
                    "allow_retry": True,
                    "max_retries": 2,
                }
            ],
        )
        executor.execute(task.id)
        step = task.steps[0]
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(step.retry_count, 2)
        self.assertEqual(task.retry_count, 2)
        self.assertEqual([r["attempt"] for r in step.retry_history], [1, 2])
        self.assertEqual(step.retry_history[0]["reason_code"], "verification_timeout")

    def test_security_denials_are_never_retried(self):
        _, planner, client, executor = build()
        client.vision.find_text = Mock(side_effect=PermissionDeniedError("denied"))
        task = make_task(
            planner,
            [
                {
                    "id": "f",
                    "action": "find_text",
                    "parameters": {"text": "x"},
                    "allow_retry": True,
                    "max_retries": 3,
                }
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(client.vision.find_text.call_count, 1)
        self.assertEqual(task.steps[0].retry_count, 0)

    def test_executor_ignores_retry_flags_on_write_steps_built_by_hand(self):
        _, _, client, executor = build()
        client.mouse.click = Mock(side_effect=RuntimeError("boom"))
        step = TaskStep(id="c", action="click", parameters={"x": 1, "y": 1})
        step.allow_retry, step.max_retries = True, 3  # bypasses the planner
        task = Task(id="manual", description="manual", steps=[step], state=TaskState.READY)
        with self.assertRaises(PlanValidationError):
            executor.add(task)  # rejected up front
        self.assertFalse(executor._may_retry(step))  # and never retried regardless


class MalformedPlanTests(unittest.TestCase):
    def test_malformed_steps_raise_validation_errors_and_leave_no_task(self):
        store, planner, _, _ = build()
        bad_plans = [
            [{"action": "observe", "max_retries": "two"}],
            [{"action": "observe", "verification": {"kind": "text_present", "bogus": 1}}],
            [{"action": "observe", "parameters": "nope"}],
            [{"action": "observe", "dependencies": "a"}],
            [{"action": "observe", "timeout_seconds": "soon"}],
            ["not an object"],
        ]
        for steps in bad_plans:
            with self.subTest(steps=steps), self.assertRaises(PlanValidationError):
                planner.create("bad", steps)
        self.assertEqual(len(store), 0)

    def test_required_parameters_and_types_are_validated_at_plan_time(self):
        _, planner, _, _ = build()
        cases = [
            {"action": "click", "parameters": {"x": 1}},
            {"action": "click", "parameters": {"x": "1", "y": 2}},
            {"action": "click", "parameters": {"x": float("nan"), "y": 2}},
            {"action": "type_text", "parameters": {}},
            {"action": "hotkey", "parameters": {"keys": []}},
            {"action": "wait", "parameters": {"seconds": -1}},
            {"action": "verify", "parameters": {"kind": "nope"}},
            {"action": "launch_rocket"},
        ]
        for step in cases:
            task = planner.create("c", [step])
            with self.subTest(step=step), self.assertRaises(PlanValidationError):
                planner.plan(task)

    def test_hand_built_cycles_and_dangling_dependencies_cannot_execute(self):
        _, planner, _, executor = build()
        task = make_task(planner, [{"id": "a", "action": "observe"}])
        task.steps = [
            TaskStep(id="a", action="observe", dependencies=("b",)),
            TaskStep(id="b", action="observe", dependencies=("a",)),
        ]
        with self.assertRaises(TaskExecutionError) as caught:
            executor.execute(task.id)
        self.assertEqual(caught.exception.code, "invalid_plan")
        task.steps = [TaskStep(id="a", action="observe", dependencies=("ghost",))]
        with self.assertRaises(TaskExecutionError):
            executor.execute(task.id)

    def test_executor_add_rejects_malformed_task_and_planning_a_running_task(self):
        _, planner, _, executor = build()
        task = Task(
            id="x", description="x", steps=[TaskStep(id="a", action="rm_rf")], state=TaskState.READY
        )
        with self.assertRaises(PlanValidationError):
            executor.add(task)
        running = make_task(planner, [{"id": "a", "action": "observe"}])
        running.state = TaskState.RUNNING
        with self.assertRaises(PlanValidationError):
            planner.plan(running)


class EmergencyStopTests(unittest.TestCase):
    def test_unreadable_permission_state_fails_closed(self):
        _, planner, client, executor = build()
        task = make_task(planner, [{"id": "o", "action": "observe"}])

        def broken():
            raise RuntimeError("cannot read state")

        client.get_permissions = broken
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.error["code"], "emergency_stop")
        self.assertEqual(client.vision.calls, 0)

    def test_stop_during_execution_prevents_further_actions(self):
        _, planner, client, executor = build()

        def capture_then_stop():
            client.stopped = True
            return SimpleNamespace(width=1, height=1)

        client.screen.capture = Mock(side_effect=capture_then_stop)
        task = make_task(
            planner,
            [
                {"id": "first", "action": "screenshot"},
                {"id": "second", "action": "screenshot", "dependencies": ["first"]},
            ],
        )
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.FAILED)
        self.assertEqual(task.error["code"], "emergency_stop")
        self.assertEqual(client.screen.capture.call_count, 1)
        self.assertEqual(task.steps[0].state, StepState.SUCCEEDED)
        self.assertEqual(task.steps[1].state, StepState.CANCELLED)

    def test_stop_interrupts_a_long_wait(self):
        _, planner, client, executor = build()
        task = make_task(planner, [{"id": "w", "action": "wait", "parameters": {"seconds": 5}}])
        thread = run_in_thread(executor, task.id)
        time.sleep(0.15)
        client.stopped = True
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertEqual(task.state, TaskState.FAILED)


class TaskStoreTests(unittest.TestCase):
    def test_store_is_bounded_and_never_evicts_active_tasks(self):
        store = TaskStore(max_tasks=2)
        first, second = store.create("one"), store.create("two")
        with self.assertRaises(TaskStoreFullError):
            store.create("three")
        self.assertEqual(len(store), 2)
        store.get(first.id)
        store.get(second.id)

    def test_oldest_terminal_task_is_evicted_to_make_room(self):
        store = TaskStore(max_tasks=2)
        done, active = store.create("done"), store.create("active")
        done.state = TaskState.COMPLETED
        newest = store.create("new")
        with self.assertRaises(KeyError):
            store.get(done.id)
        self.assertIs(store.get(active.id), active)
        self.assertIs(store.get(newest.id), newest)

    def test_duplicate_ids_and_bad_limits_are_rejected(self):
        store = TaskStore(max_tasks=3)
        task = store.create("a")
        with self.assertRaises(ValueError):
            store.add(Task(id=task.id, description="other"))
        self.assertIs(store.add(task), task)  # re-adding the same object is a no-op
        for bad in (0, -1, True, "5"):
            with self.assertRaises(ValueError):
                TaskStore(max_tasks=bad)

    def test_listener_failures_do_not_break_execution(self):
        _, planner, _, executor = build()
        executor.add_listener(Mock(side_effect=RuntimeError("listener bug")))
        task = make_task(planner, [{"id": "o", "action": "observe"}])
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.COMPLETED)

    def test_verification_results_are_bounded(self):
        task = Task(id="t", description="t")
        for index in range(700):
            task.add_verification_result({"i": index})
        self.assertEqual(len(task.verification_results), 500)
        self.assertEqual(task.verification_results[-1]["i"], 699)


if __name__ == "__main__":
    unittest.main()
