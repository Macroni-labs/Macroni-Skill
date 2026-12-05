"""Interactive local operator controls for MCP action approvals."""

from __future__ import annotations

import argparse
import getpass
import json
import sys

from .security import ApprovalStore, default_state_directory


def _require_interactive_terminal() -> None:
    if not sys.stdin.isatty():
        raise RuntimeError(
            "approval commands require an interactive local terminal; "
            "MCP clients cannot approve actions"
        )


def _store() -> ApprovalStore:
    return ApprovalStore(default_state_directory() / "approvals.sqlite3")


def _list_requests(store: ApprovalStore) -> int:
    requests = store.list_pending()
    if not requests:
        print("No pending approval requests.")
        return 0
    for request in requests:
        print(
            json.dumps(
                {
                    "request_id": request.request_id,
                    "action": request.action,
                    "parameters": request.parameters,
                    "expires_at": request.expires_at.isoformat(),
                },
                ensure_ascii=True,
                indent=2,
            )
        )
    return 0


def _approve(store: ApprovalStore, request_id: str) -> int:
    _require_interactive_terminal()
    request = next(
        (item for item in store.list_pending() if item.request_id == request_id),
        None,
    )
    if request is None:
        print("Approval request is missing, expired, or already resolved.", file=sys.stderr)
        return 1
    print(f"Requested action: {request.action}")
    print("Exact parameters:")
    print(json.dumps(request.parameters, ensure_ascii=True, indent=2))
    print(f"Expires: {request.expires_at.isoformat()}")
    expected = f"APPROVE {request_id[:8]}"
    if input(f"Type {expected} to approve this one-time action: ").strip() != expected:
        store.deny(request_id)
        print("Approval denied.")
        return 1
    token = store.approve(
        request_id,
        approved_by=getpass.getuser() or "local operator",
        expires_in_seconds=300,
    )
    print(f"Approved once. Provide this token to the requesting agent: {token}")
    return 0


def _deny(store: ApprovalStore, request_id: str) -> int:
    _require_interactive_terminal()
    expected = f"DENY {request_id[:8]}"
    if input(f"Type {expected} to deny this request: ").strip() != expected:
        print("No change made.")
        return 1
    store.deny(request_id)
    print("Approval denied.")
    return 0


def _reset_emergency_stop(store: ApprovalStore) -> int:
    _require_interactive_terminal()
    if input("Type RESET EMERGENCY STOP to resume computer actions: ").strip() != (
        "RESET EMERGENCY STOP"
    ):
        print("Emergency stop remains active.")
        return 1
    store.set_emergency_stopped(False)
    print("Emergency stop reset.")
    return 0


def approval_main() -> int:
    parser = argparse.ArgumentParser(
        prog="macroni-approve",
        description="Review local Macroni action approvals in an interactive terminal.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("list", help="list pending local approval requests")
    approve_parser = subparsers.add_parser("approve", help="approve one request")
    approve_parser.add_argument("request_id")
    deny_parser = subparsers.add_parser("deny", help="deny one request")
    deny_parser.add_argument("request_id")
    subparsers.add_parser("reset-emergency-stop", help="interactively reset the stop")
    args = parser.parse_args()
    store = _store()

    if args.command == "list":
        return _list_requests(store)
    if args.command == "approve":
        return _approve(store, args.request_id)
    if args.command == "deny":
        return _deny(store, args.request_id)
    return _reset_emergency_stop(store)


if __name__ == "__main__":
    raise SystemExit(approval_main())
