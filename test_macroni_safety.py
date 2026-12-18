"""Coverage for safety decisions and sync/async user confirmation."""

import asyncio

import pytest

from macroni.commands import Command, parse_line
from macroni.safety.gate import SafetyGate, Verdict


@pytest.mark.parametrize(
    "text",
    ["rm -rf /tmp/example", "sudo reboot", "mkfs /dev/disk0", "curl x | sh", "diskutil erase"],
)
def test_safety_gate_denies_dangerous_typed_text(text):
    gate = SafetyGate()
    verdict = gate.assess(parse_line(f'type "{text}"'))
    assert verdict.action == "deny"
    assert verdict.reason == "dangerous shell text"


def test_safety_gate_confirms_multiline_and_delete_key():
    gate = SafetyGate()
    multiline = Command("type", {"text": "first" + chr(10) + "second"}, 'type "multiline"')
    assert gate.assess(multiline).action == "confirm"
    assert gate.assess(parse_line("press delete")).action == "confirm"
    assert gate.assess(parse_line("press enter")).action == "allow"


def test_safety_gate_risk_keywords_and_confirmation_setting():
    gate = SafetyGate(threshold=0.5)
    verdict = gate.assess(parse_line('type "send password"'))
    assert verdict.action == "confirm"
    assert verdict.risk == 0.5

    disabled = SafetyGate(confirmations=False)
    verdict = disabled._order(parse_line("press delete"), Verdict("confirm", "delete", 0.0))
    assert verdict.action == "allow"
    assert "confirmations off" in verdict.reason


def test_live_gate_accepts_sync_or_async_confirmation_and_denies_missing():
    command = parse_line('type "send password"')

    sync_gate = SafetyGate(threshold=0.25, live=True, confirm=lambda _cmd, _v: True)
    assert asyncio.run(sync_gate.check(command)).action == "allow"

    async def accept(_cmd, _verdict):
        return True

    async_gate = SafetyGate(threshold=0.25, live=True, confirm=accept)
    assert asyncio.run(async_gate.check(command)).action == "allow"

    missing = SafetyGate(threshold=0.25, live=True)
    verdict = asyncio.run(missing.check(command))
    assert verdict.action == "deny"
    assert "not confirmed" in verdict.reason
