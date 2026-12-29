"""macroni command line: run | doctor | mcp

Run an agent task, check the environment, or serve the MCP server.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from .agent import Agent, AgentOptions
from .config import ConfigError, load_config
from .providers import create as create_provider

# Ensure the project root (where server.py lives) is importable so the MCP
# subcommand can launch server.main() both from a source checkout and from an
# installed package.
_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from server import mcp as _mcp_server  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="macroni", description="Macroni desktop agent")
    p.add_argument("--version", action="version", version="macroni 0.2.0")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="run an agent task")
    r.add_argument("--text", required=True, help="task text")
    r.add_argument("--provider", help="vendor:model (e.g. openrouter:google/gemini-3.1-flash-lite)")
    r.add_argument("--live", action="store_true", help="inject real input (default: dry-run)")
    r.add_argument("--no-confirm", action="store_true", help="never ask before high-risk actions")
    r.add_argument("--max-turns", type=int)
    r.add_argument("--preview", action="store_true", help="review planned commands before executing")
    r.add_argument("--max-commands-per-minute", type=int, default=60, help="max commands per minute (rate limit)")
    r.add_argument("--config", help="TOML config path")
    r.set_defaults(func=cmd_run)

    d = sub.add_parser("doctor", help="check environment readiness")
    d.add_argument("--config", help="TOML config path")
    d.set_defaults(func=cmd_doctor)

    m = sub.add_parser("mcp", help="run the MCP stdio server")
    m.set_defaults(func=cmd_mcp)

    i = sub.add_parser("interactive", help="interactive REPL for agent tasks")
    i.add_argument("--provider", help="vendor:model (e.g. openrouter:google/gemini-3.1-flash-lite)")
    i.add_argument("--no-confirm", action="store_true", help="never ask before high-risk actions")
    i.add_argument("--config", help="TOML config path")
    i.set_defaults(func=cmd_interactive)

    return p


def _config_from_args(args) -> tuple:
    cfg = load_config(getattr(args, "config", None))
    overrides = {}
    if getattr(args, "provider", None):
        overrides["provider"] = args.provider
    if getattr(args, "live", None):
        cfg.dry_run = False
    if getattr(args, "no_confirm", None):
        cfg.confirmations = False
    if getattr(args, "max_turns", None):
        cfg.max_turns = args.max_turns
    return cfg, overrides


def cmd_run(args) -> int:
    cfg, overrides = _config_from_args(args)
    opts = AgentOptions(
        provider=overrides.get("provider", cfg.provider),
        dry_run=cfg.dry_run,
        max_turns=cfg.max_turns,
        max_seconds=cfg.max_seconds,
        max_tokens=cfg.max_tokens,
        risk_threshold=cfg.risk_threshold,
        confirmations=cfg.confirmations,
        preview=getattr(args, "preview", False),
        max_commands_per_minute=getattr(args, "max_commands_per_minute", 60),
    )
    agent = Agent(provider=opts.provider, config=cfg, options=opts)
    try:
        import time as _time

        t0 = _time.monotonic()
        result = agent.run_sync(args.text)
        elapsed = _time.monotonic() - t0
    finally:
        agent.close()
    if result.error:
        print(
            f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
            f" ({elapsed:.1f}s)"
        )
        print(f"  error: {result.error}")
    else:
        print(
            f"result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"
            f" ({elapsed:.1f}s)" + (f": {result.summary}" if result.summary else "")
        )
    return 0 if result.status in {"done"} else 1


def cmd_doctor(args) -> int:
    cfg = load_config(getattr(args, "config", None))
    print("macroni doctor\n")
    print(f"  provider: {cfg.provider}")
    src = cfg.api_key_source(cfg.provider.split(":")[0]) if ":" in cfg.provider else None
    if src:
        print(f"  key: found in ${src}")
    else:
        vendor = cfg.provider.split(":")[0]
        envs = " | ".join(cfg.key_envs.get(vendor, []))
        print(f"  key: missing ({envs})")
    print(f"  dry_run: {cfg.dry_run}")
    print(f"  max_turns: {cfg.max_turns}")
    print(f"  data_dir: {cfg.data_dir}")
    # Try to instantiate the provider to confirm it imports.
    try:
        vendor, model = cfg.provider.split(":", 1)
        p = create_provider(cfg.provider, cfg)
        print(f"  provider {vendor}:{model} loads OK (supports_images={p.supports_images})")
    except Exception as exc:
        print(f"  provider load FAILED: {type(exc).__name__}: {exc}")
        return 1
    print("\nAll good.")
    return 0


def cmd_mcp(args) -> int:
    """Run the MCP stdio server."""
    logging.basicConfig(
        level=os.environ.get("MACRONI_LOG_LEVEL", "WARNING").upper(),
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    _logger = logging.getLogger("macroni.cli")
    _logger.info("Starting Macroni MCP server over stdio")
    _mcp_server.run()
    return 0


def cmd_interactive(args) -> int:
    """Interactive REPL: type tasks, see results, type 'quit' to exit."""
    import asyncio

    from .agent import Agent, AgentOptions

    cfg = load_config(getattr(args, "config", None))
    opts = AgentOptions(
        provider=getattr(args, "provider", None) or cfg.provider,
        dry_run=True,
        max_turns=cfg.max_turns,
        max_seconds=cfg.max_seconds,
        max_tokens=cfg.max_tokens,
        risk_threshold=cfg.risk_threshold,
        confirmations=not getattr(args, "no_confirm", False),
    )
    print("Macroni interactive agent (dry-run mode). Type a task, or 'quit' to exit.")
    agent = Agent(provider=opts.provider, config=cfg, options=opts)
    loop = asyncio.new_event_loop()
    try:
        while True:
            try:
                text = input("\nmacroni> ").strip()
            except EOFError:
                print()
                break
            if not text or text.lower() in {"quit", "exit", "q"}:
                break
            if text.lower() in {"help", "?"}:
                print(
                    "Commands: any task description (e.g. 'open Safari and search for flights'). "
                    "Type 'quit' to exit. Dry-run mode: nothing is injected."
                )
                continue
            try:
                result = loop.run_until_complete(agent.run(text))
            except Exception as exc:  # pragma: no cover - defensive
                print(f"  error: {type(exc).__name__}: {exc}")
                continue
            if result.error:
                print(
                    f"  result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"  # noqa: E501
                )
                print(f"  error: {result.error}")
            else:
                print(
                    f"  result: {result.status} after {result.turns} turn(s), {result.commands} command(s)"  # noqa: E501
                    + (f": {result.summary}" if result.summary else "")
                )
    finally:
        loop.close()
        agent.close()
    print("Goodbye.")
    return 0


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
