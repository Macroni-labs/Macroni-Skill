import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

from macro_recorder import (
    ActionRisk,
    ApprovalStore,
    ConfigurationError,
    PermissionDecision,
    PermissionDeniedError,
    SecurityEngine,
)


class SecurityEngineTests(unittest.TestCase):
    def test_concurrent_consumption_allows_only_one_execution(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            request = store.request("click", {"x": 1, "y": 2}, expires_in_seconds=60)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )

            def consume():
                return store.consume(token, "click", {"x": 1, "y": 2})

            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(executor.map(lambda _: consume(), range(8)))
            self.assertEqual(results.count(True), 1)
            self.assertTrue(all(result is not False for result in results if result is not True))

    def test_symlink_database_is_rejected(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "target.sqlite3"
            target.touch()
            link = Path(directory) / "approvals.sqlite3"
            link.symlink_to(target)
            store = ApprovalStore(link)
            with self.assertRaisesRegex(ConfigurationError, "symbolic link"):
                store.emergency_stopped()

    def test_symlink_database_directory_is_rejected(self):
        with TemporaryDirectory() as directory:
            target = Path(directory) / "target"
            target.mkdir()
            link = Path(directory) / "approvals"
            link.symlink_to(target, target_is_directory=True)
            store = ApprovalStore(link / "approvals.sqlite3")
            with self.assertRaisesRegex(
                ConfigurationError, "directory must not be a symbolic link"
            ):
                store.emergency_stopped()

    def test_low_risk_is_allowed_by_default(self):
        engine = SecurityEngine()
        self.assertEqual(
            engine.authorize("screenshot", ActionRisk.LOW),
            PermissionDecision.ALLOWED,
        )

    def test_high_risk_cannot_be_automatically_allowed(self):
        with self.assertRaisesRegex(ConfigurationError, "high-risk"):
            SecurityEngine(allow_high_risk=True)

    def test_medium_risk_requires_explicit_approval(self):
        engine = SecurityEngine()
        self.assertEqual(
            engine.authorize("type_text", ActionRisk.MEDIUM),
            PermissionDecision.APPROVAL_REQUIRED,
        )
        with self.assertRaises(PermissionDeniedError):
            engine.require_authorized("type_text", ActionRisk.MEDIUM)

    def test_one_time_grant_is_action_specific_and_consumed(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            parameters = {"button": "left"}
            request = engine.request_approval("click", parameters)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.ALLOWED,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.APPROVAL_REQUIRED,
            )

    def test_grant_cannot_authorize_a_different_action(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            request = engine.request_approval("click", {"button": "left"})
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            self.assertEqual(
                engine.authorize(
                    "type_text",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters={"text": "x"},
                ),
                PermissionDecision.DENIED,
            )

    def test_grant_is_bound_to_exact_parameters(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            parameters = {"x": 10, "y": 20}
            request = engine.request_approval("click", parameters)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters={"x": 10, "y": 21},
                ),
                PermissionDecision.DENIED,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.ALLOWED,
            )

    def test_persistent_local_approval_is_parameter_bound_and_one_time(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            parameters = {"x": 30, "y": 40, "button": "left", "clicks": 1}
            request = engine.request_approval("click", parameters)
            self.assertEqual(len(store.list_pending()), 1)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.ALLOWED,
            )
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.APPROVAL_REQUIRED,
            )

    def test_local_approval_rejects_parameter_change_and_expired_request(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            request = engine.request_approval("type_text", {"text": "safe"}, expires_in_seconds=60)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            self.assertEqual(
                engine.authorize(
                    "type_text",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters={"text": "changed"},
                ),
                PermissionDecision.DENIED,
            )

            expired = engine.request_approval("click", {"x": 1, "y": 1}, expires_in_seconds=0.001)
            time.sleep(0.01)
            with self.assertRaises(PermissionDeniedError):
                store.approve(
                    expired.request_id,
                    approved_by="local operator",
                    expires_in_seconds=60,
                )
            self.assertEqual(store.list_pending(), ())
            self.assertTrue(store.audit_log())

    def test_expired_grant_is_rejected_and_cannot_be_reused(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            parameters = {"x": 1, "y": 2}
            request = engine.request_approval("click", parameters)
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=0.01,
            )
            time.sleep(0.02)
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters=parameters,
                ),
                PermissionDecision.DENIED,
            )
            with self.assertRaises(ConfigurationError):
                store.approve(
                    request.request_id,
                    approved_by="local operator",
                    expires_in_seconds=float("inf"),
                )

    def test_emergency_stop_clears_grants_and_denies_all_actions(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            engine = SecurityEngine(approval_store=store)
            request = engine.request_approval("click", {"button": "left"})
            token = store.approve(
                request.request_id,
                approved_by="local operator",
                expires_in_seconds=60,
            )
            engine.emergency_stop()
            self.assertTrue(engine.emergency_stopped)
            self.assertEqual(
                engine.authorize(
                    "click",
                    ActionRisk.MEDIUM,
                    approval_token=token,
                    parameters={"button": "left"},
                ),
                PermissionDecision.DENIED,
            )
            engine.reset_emergency_stop()
            self.assertFalse(engine.emergency_stopped)
            self.assertEqual(store.audit_log()[-1]["action"], "reset_emergency_stop")

    def test_emergency_stop_persists_across_engine_instances(self):
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            SecurityEngine(approval_store=store).emergency_stop()
            second = SecurityEngine(approval_store=store)
            self.assertTrue(second.emergency_stopped)
            self.assertEqual(
                second.authorize("screenshot", ActionRisk.LOW),
                PermissionDecision.DENIED,
            )

    def test_audit_records_authorization_attempts(self):
        engine = SecurityEngine(max_audit_items=2)
        engine.authorize("screenshot", ActionRisk.LOW)
        engine.authorize("click", ActionRisk.MEDIUM)
        engine.authorize("delete", ActionRisk.HIGH)
        self.assertEqual(len(engine.audit), 2)
        self.assertEqual(engine.audit[-1].action, "delete")
