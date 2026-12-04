import unittest

from macro_recorder import (
    ActionRisk,
    PermissionDecision,
    PermissionDeniedError,
    SecurityEngine,
)


class SecurityEngineTests(unittest.TestCase):
    def test_low_risk_is_allowed_by_default(self):
        engine = SecurityEngine()
        self.assertEqual(
            engine.authorize("screenshot", ActionRisk.LOW),
            PermissionDecision.ALLOWED,
        )

    def test_medium_risk_requires_explicit_approval(self):
        engine = SecurityEngine()
        self.assertEqual(
            engine.authorize("type_text", ActionRisk.MEDIUM),
            PermissionDecision.APPROVAL_REQUIRED,
        )
        with self.assertRaises(PermissionDeniedError):
            engine.require_authorized("type_text", ActionRisk.MEDIUM)

    def test_one_time_grant_is_action_specific_and_consumed(self):
        engine = SecurityEngine()
        grant = engine.grant(
            "click",
            approved_by="test user",
            expires_in_seconds=60,
        )
        self.assertEqual(
            engine.authorize(
                "click", ActionRisk.MEDIUM, approval_token=grant.token
            ),
            PermissionDecision.ALLOWED,
        )
        self.assertEqual(
            engine.authorize(
                "click", ActionRisk.MEDIUM, approval_token=grant.token
            ),
            PermissionDecision.APPROVAL_REQUIRED,
        )

    def test_grant_cannot_authorize_a_different_action(self):
        engine = SecurityEngine()
        grant = engine.grant("click", approved_by="test user")
        self.assertEqual(
            engine.authorize(
                "type_text", ActionRisk.MEDIUM, approval_token=grant.token
            ),
            PermissionDecision.DENIED,
        )

    def test_emergency_stop_clears_grants_and_denies_all_actions(self):
        engine = SecurityEngine()
        grant = engine.grant("click", approved_by="test user")
        engine.emergency_stop()
        self.assertTrue(engine.emergency_stopped)
        self.assertEqual(
            engine.authorize(
                "click", ActionRisk.MEDIUM, approval_token=grant.token
            ),
            PermissionDecision.DENIED,
        )
        engine.reset_emergency_stop()
        self.assertFalse(engine.emergency_stopped)

    def test_audit_records_authorization_attempts(self):
        engine = SecurityEngine(max_audit_items=2)
        engine.authorize("screenshot", ActionRisk.LOW)
        engine.authorize("click", ActionRisk.MEDIUM)
        engine.authorize("delete", ActionRisk.HIGH)
        self.assertEqual(len(engine.audit), 2)
        self.assertEqual(engine.audit[-1].action, "delete")
