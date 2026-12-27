"""Safety gate: allow / confirm / deny every command before it runs.

Order of checks:
1. Hard deny rules (dangerous shell text such as rm -rf, sudo, curl | sh).
2. Confirm rules (multiline text that presses Return mid-stream).
3. A keyword heuristic scores mutating commands; at or above the threshold
   the command needs confirmation.
4. A floor: a target element whose own name is a risky word ("Delete",
   "Send", "Submit", "Pay") always asks.

`confirmations=False` turns every `confirm` into `allow`; deny rules still
apply. In dry-run nothing is injected, so `confirm` verdicts are reported as
"would ask" and the run continues.
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from inspect import isawaitable

from ..commands import Command

DENY_TEXT = re.compile(
    r"(rm\s+-[a-z]*r[a-z]*f|rm\s+-[a-z]*f[a-z]*r|\bsudo\b|\bmkfs\b|\bdd\s+if=|:\(\)\s*\{|"
    r"curl[^|]*\|\s*(ba|z)?sh|wget[^|]*\|\s*(ba|z)?sh|\bdiskutil\s+erase|csrutil\s+disable)",
    re.I,
)
# Credential-like patterns: API keys, tokens, passwords in LLM-provided text.
CREDENTIAL_PATTERN = re.compile(
    r"(sk-[A-Za-z0-9]{20,}|"          # OpenAI-style keys
    r"[A-Za-z0-9]{32,}|"              # Long hex tokens
    r"(api[_-]?key|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*[\S]{8,}|"  # key=value
    r"(password|passwd|pwd)\s*[:=]\s*[\S]{6,})",  # password=value
    re.I,
)
# Floor: element names that always require confirmation, whatever the score.
RISKY_ELEMENT_WORDS = {
    "delete",
    "remove",
    "erase",
    "send",
    "submit",
    "pay",
    "purchase",
    "buy",
    "credential",
    "password",
    "login",
    "sign out",
    "log out",
    "format",
    "reset",
}
CONFIRM_KEYWORDS = {
    "delete",
    "remove",
    "erase",
    "send",
    "pay",
    "purchase",
    "buy",
    "submit",
    "credential",
    "password",
    "login",
}


@dataclass
class Verdict:
    action: str  # "allow" | "confirm" | "deny"
    reason: str = ""
    risk: float | None = None


class SafetyGate:
    def __init__(
        self,
        *,
        threshold: float = 0.6,
        confirm: Callable[[Command, Verdict], Awaitable[bool] | bool] | None = None,
        live: bool = False,
        confirmations: bool = True,
    ) -> None:
        self.threshold = threshold
        self.confirm = confirm
        self.live = live
        self.confirmations = confirmations

    def rule_check(self, cmd: Command) -> Verdict | None:
        if cmd.verb == "type":
            text = cmd.args.get("text", "")
            if DENY_TEXT.search(text):
                return Verdict("deny", "dangerous shell text")
            if CREDENTIAL_PATTERN.search(text):
                return Verdict("deny", "credential or secret in typed text")
            if "\n" in text or "\r" in text:
                return Verdict("confirm", "multiline text presses Return")
        if cmd.verb == "press":
            key = str(cmd.args.get("key", ""))
            if key in {"delete", "forwarddelete"}:
                return Verdict("confirm", f"deletes: {key}")
        return None

    def keyword_score(self, cmd: Command) -> float:
        """Simple heuristic risk score for a mutating command."""
        text_parts = []
        if cmd.verb == "type":
            text_parts.append(str(cmd.args.get("text", "")))
        if cmd.verb == "press":
            text_parts.append(str(cmd.args.get("key", "")))
        if cmd.verb == "click_element":
            text_parts.append(str(cmd.args.get("element_id", "")))
        joined = " ".join(text_parts).lower()
        score = 0.0
        for kw in CONFIRM_KEYWORDS:
            if kw in joined:
                score += 0.25
        # Coordinate clicks on unknown targets get a low baseline risk.
        if cmd.verb in {"click", "double", "right_click"}:
            score += 0.1
        return min(1.0, score)

    def assess(self, cmd: Command) -> Verdict:
        """Rules + heuristic score, no user interaction."""
        v = self.rule_check(cmd)
        if v is not None:
            return v
        score = self.keyword_score(cmd)
        if score >= self.threshold:
            return Verdict("confirm", f"risk {score:.2f} >= {self.threshold}", score)
        # Floor: an element whose own name says delete/send/pay/etc. always asks,
        # whatever the score (the decider's score varies call to call).
        target = self._element_label(cmd)
        target_lower = str(target).lower()
        for word in RISKY_ELEMENT_WORDS:
            if word in target_lower:
                return Verdict(
                    "confirm",
                    f"target is {target!r}",
                    score,
                )
        return Verdict("allow", "", score)

    @staticmethod
    def _element_label(cmd: Command) -> str:
        """Extract the human-readable label of the target element from a command.

        Element commands carry ``{"element": {"label": "Delete", ...}}`` in args.
        Text-based commands carry ``{"label": "..."}`` or ``{"text": "..."}``.
        Returns the label string, or "" when there is no element context.
        """
        element = cmd.args.get("element")
        if isinstance(element, dict):
            label = element.get("label", "")
            if isinstance(label, str) and label.strip():
                return label.strip()
        for key in ("label", "text"):
            value = cmd.args.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        return ""

    async def check(self, cmd: Command) -> Verdict:
        """Assess and, if confirming in live mode, ask the user."""
        v = self.assess(cmd)
        v = self._order(cmd, v)
        if v.action == "confirm" and self.live:
            ok = False
            if self.confirm is not None:
                try:
                    result = self.confirm(cmd, v)
                    ok = await result if isawaitable(result) else result
                except Exception:
                    ok = False
            if ok:
                v.action, v.reason = "allow", v.reason + " (confirmed by user)"
            else:
                v.action, v.reason = "deny", v.reason + " (not confirmed)"
        return v

    def _order(self, cmd: Command, v: Verdict) -> Verdict:
        if v.action == "confirm" and not self.confirmations:
            return Verdict("allow", v.reason + " (confirmations off)", v.risk)
        return v


async def terminal_confirm(cmd: Command, verdict: Verdict) -> bool:
    """Prompt in the terminal: y/N. Missing answer counts as no."""
    prompt = f"\n[confirm] {cmd.raw}  ({verdict.reason}). Run it? [y/N] "
    try:
        answer = await _ainput(prompt)
    except Exception:
        return False
    return answer.strip().lower() in {"y", "yes"}


async def _ainput(prompt: str) -> str:
    import asyncio

    return await asyncio.to_thread(input, prompt)
