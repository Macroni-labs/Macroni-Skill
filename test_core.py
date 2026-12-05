import unittest

from macro_recorder import (
    ConfigurationError,
    ExecutionLifecycle,
    ExecutionState,
    MacroniConfig,
    OperationCancelledError,
    OperationTimeoutError,
    UnsupportedOperationError,
)


class MacroniCoreTests(unittest.TestCase):
    def test_timeout_and_unsupported_exceptions_are_exported(self):
        with self.assertRaisesRegex(OperationTimeoutError, ""):
            raise OperationTimeoutError("test")
        with self.assertRaisesRegex(UnsupportedOperationError, "Linux"):
            raise UnsupportedOperationError("unsupported on Linux")

    def test_configuration_validation(self):
        MacroniConfig(operation_timeout_seconds=1, max_history_items=2)
        for timeout in (0, -1, True, "30", float("inf"), float("nan")):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ConfigurationError):
                    MacroniConfig(operation_timeout_seconds=timeout)
        for limit in (0, -1, True, 1.5):
            with self.subTest(limit=limit):
                with self.assertRaises(ConfigurationError):
                    MacroniConfig(max_history_items=limit)

    def test_lifecycle_success_and_history(self):
        lifecycle = ExecutionLifecycle("take screenshot")
        lifecycle.start()
        lifecycle.succeed({"capture": "complete"})

        self.assertEqual(lifecycle.state, ExecutionState.SUCCEEDED)
        self.assertEqual(lifecycle.history[0].state, ExecutionState.PENDING)
        self.assertEqual(lifecycle.history[-1].state, ExecutionState.SUCCEEDED)
        self.assertEqual(lifecycle.history[-1].details["capture"], "complete")

    def test_lifecycle_cancellation_is_terminal(self):
        lifecycle = ExecutionLifecycle("cancelled task")
        lifecycle.start()
        lifecycle.cancel()

        self.assertEqual(lifecycle.state, ExecutionState.CANCELLED)
        with self.assertRaises(OperationCancelledError):
            lifecycle.succeed()

    def test_history_is_bounded(self):
        lifecycle = ExecutionLifecycle("bounded task", MacroniConfig(max_history_items=2))
        lifecycle.start()
        lifecycle.fail(ValueError("test failure"))

        self.assertEqual(len(lifecycle.history), 2)
        self.assertEqual(lifecycle.history[-1].sequence, 3)

    def test_invalid_name_is_rejected(self):
        with self.assertRaises(ConfigurationError):
            ExecutionLifecycle("  ")
