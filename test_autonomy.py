import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from macro_recorder import PermissionDeniedError
from macro_recorder.autonomy import (
    StepState,
    TaskExecutor,
    TaskPlanner,
    TaskState,
    TaskStore,
)


class MockVision:
    def __init__(self) -> None:
        self.observation = SimpleNamespace(
            id="observation_1",
            fingerprint="f" * 64,
            text=(SimpleNamespace(text="Ready", confidence=0.95),),
            elements=(),
        )

    def observe(self):
        return self.observation

    def find_text(self, text):
        return ()

    def find_element(self, label):
        return ()

    def find_button(self, label):
        return ()

    def find_input_field(self, label):
        return ()

    def click_element(self, element_id, approval_token=None):
        return SimpleNamespace(id=element_id, label="Continue")


class MockClient:
    def __init__(self) -> None:
        self.vision = MockVision()
        self.screen = SimpleNamespace(
            capture=Mock(return_value=SimpleNamespace(width=100, height=100))
        )
        self.mouse = SimpleNamespace(
            click=Mock(side_effect=PermissionDeniedError("approval required")),
            double_click=Mock(),
            right_click=Mock(),
            move=Mock(),
            drag=Mock(),
            scroll=Mock(),
        )
        self.keyboard = SimpleNamespace(
            type_text=Mock(return_value=4),
            press_key=Mock(),
            hotkey=Mock(),
        )

    def get_permissions(self):
        return {"emergency_stopped": False}


class AutonomyTests(unittest.TestCase):
    def make_executor(self):
        store = TaskStore()
        planner = TaskPlanner(store)
        executor = TaskExecutor(MockClient(), store)
        return store, planner, executor

    def test_natural_language_planning_is_conservative(self):
        store, planner, _ = self.make_executor()
        task = planner.create("take screenshot\nwait 0.01 seconds")
        planned = planner.plan(task)
        self.assertEqual(planned.state, TaskState.READY)
        self.assertEqual([step.action for step in planned.steps], ["screenshot", "wait"])
        with self.assertRaises(ValueError):
            planner.parse_natural_language("launch the secret application")

    def test_structured_plan_validates_dependencies_cycles_and_duplicates(self):
        store, planner, _ = self.make_executor()
        task = planner.create(
            "dependency test",
            [
                {"id": "a", "action": "observe", "dependencies": ["b"]},
                {
                    "id": "b",
                    "action": "wait",
                    "parameters": {"seconds": 0.01},
                    "dependencies": ["a"],
                },
            ],
        )
        with self.assertRaises(ValueError):
            planner.plan(task)

        duplicate = planner.create(
            "duplicate",
            [
                {"id": "a", "action": "observe"},
                {"id": "a", "action": "observe"},
            ],
        )
        with self.assertRaises(ValueError):
            planner.plan(duplicate)

    def test_sequential_execution_and_completion_report(self):
        store, planner, executor = self.make_executor()
        task = planner.create(
            "sequence",
            [
                {"id": "capture", "action": "screenshot"},
                {
                    "id": "verify",
                    "action": "verify",
                    "dependencies": ["capture"],
                    "parameters": {
                        "kind": "text_present",
                        "text": "Ready",
                        "timeout_seconds": 1,
                    },
                },
            ],
        )
        planner.plan(task)
        executor.add(task)
        executed = executor.execute(task.id)
        report = executor.report(task.id)
        self.assertEqual(executed.state, TaskState.COMPLETED)
        self.assertEqual(report.completed_steps, 2)
        self.assertEqual(report.failed_steps, 0)

    def test_conditional_skip_and_previous_dependencies(self):
        store, planner, executor = self.make_executor()
        task = planner.create(
            "conditional",
            [
                {"id": "first", "action": "observe"},
                {
                    "id": "skipped",
                    "action": "wait",
                    "parameters": {"seconds": 0.01},
                    "dependencies": ["first"],
                    "condition": {"kind": "previous_failed"},
                },
            ],
        )
        planner.plan(task)
        result = executor.execute(task.id)
        skipped = next(step for step in result.steps if step.id == "skipped")
        self.assertEqual(skipped.state, StepState.SKIPPED)
        self.assertEqual(result.state, TaskState.COMPLETED)

    def test_verification_failure_and_recovery_retry(self):
        store, planner, executor = self.make_executor()
        executor.client.vision.observation.text = (
            SimpleNamespace(text="Missing", confidence=0.95),
        )
        task = planner.create(
            "verification",
            [
                {
                    "id": "check",
                    "action": "verify",
                    "parameters": {
                        "kind": "text_present",
                        "text": "Ready",
                        "timeout_seconds": 0.01,
                        "poll_seconds": 0.01,
                    },
                    "allow_retry": True,
                    "max_retries": 1,
                },
            ],
        )
        planner.plan(task)
        result = executor.execute(task.id)
        self.assertEqual(result.state, TaskState.FAILED)
        self.assertEqual(result.steps[0].retry_count, 1)
        self.assertEqual(result.error["code"], "step_failed")

    def test_pause_resume_and_cancel_are_cooperative(self):
        store, planner, executor = self.make_executor()
        task = planner.create(
            "pause",
            [
                {"id": "wait", "action": "wait", "parameters": {"seconds": 0.05}},
                {"id": "after", "action": "observe", "dependencies": ["wait"]},
            ],
        )
        planner.plan(task)

        paused = executor.pause(task.id)
        self.assertTrue(paused.pause_requested)
        resumed = executor.resume(task.id)
        self.assertEqual(resumed.state, TaskState.COMPLETED)

        cancelled_task = planner.create(
            "cancel",
            [{"id": "wait", "action": "wait", "parameters": {"seconds": 1}}],
        )
        planner.plan(cancelled_task)
        cancelled_task.cancel_requested = True
        cancelled = executor.execute(cancelled_task.id)
        self.assertEqual(cancelled.state, TaskState.CANCELLED)

    def test_write_actions_require_approval_tokens_or_sdk_security(self):
        store, planner, executor = self.make_executor()
        task = planner.create(
            "click",
            [
                {
                    "id": "click",
                    "action": "click",
                    "parameters": {"x": 10, "y": 20, "button": "left", "clicks": 1},
                }
            ],
        )
        planner.plan(task)
        task_result = executor.execute(task.id)
        self.assertEqual(task_result.state, TaskState.FAILED)
        self.assertEqual(task_result.steps[0].error["code"], "action_failed")

    def test_loop_limit_is_bounded(self):
        store, planner, executor = self.make_executor()
        task = planner.create(
            "loop",
            [{"id": "observe", "action": "observe"}],
        )
        planner.plan(task)
        task.result = None
        executor.execute(task.id)
        self.assertEqual(task.state, TaskState.COMPLETED)

    def test_emergency_stop_blocks_task_execution(self):
        store, planner, executor = self.make_executor()
        executor.client.get_permissions = lambda: {"emergency_stopped": True}
        task = planner.create("observe", [{"id": "observe", "action": "observe"}])
        planner.plan(task)
        result = executor.execute(task.id)
        self.assertEqual(result.state, TaskState.FAILED)
        self.assertEqual(result.error["code"], "emergency_stop")


if __name__ == "__main__":
    unittest.main()
