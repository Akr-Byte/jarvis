"""Jarvis CLI entrypoint: v0.8 surface (ide/proof/permissions/trust/dashboard).

Consolidated from v08_main in the 0.23 adoption wave; v08_main remains as a
compatibility shim. Delegation order is unchanged: cloud rejection, then
v0.8 commands, then v07 optimize, v061 plugin, v06 platform, v05, main.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .client import APIError
from .dashboard import render_dashboard, watch_dashboard
from .main import provider_options
from .proof_runtime import PermissionPolicy, proof_path, trusted_permissions_path
from .sdk import LocalJarvis
from .workspace_trust import (
    is_workspace_trusted,
    trust_file,
    trust_workspace,
    untrust_workspace,
)


def _provider_options(parser: argparse.ArgumentParser) -> None:
    provider_options(
        parser,
        providers=("openai",),
        max_steps=20,
        include_api_key_options=False,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="jarvis-v08", add_help=False)
    subs = parser.add_subparsers(dest="command")

    ide = subs.add_parser("ide")
    ide_sub = ide.add_subparsers(dest="action", required=True)
    ide_serve = ide_sub.add_parser("serve")
    ide_serve.add_argument("--workspace", default=".")
    _provider_options(ide_serve)

    proof = subs.add_parser("proof")
    proof.add_argument("--workspace", default=".")
    proof.add_argument("--run-id")

    permissions = subs.add_parser("permissions")
    permissions.add_argument("--workspace", default=".")

    trust = subs.add_parser("trust")
    trust.add_argument("--workspace", default=".")
    trust.add_argument("--revoke", action="store_true")
    trust.add_argument("--status", action="store_true")

    dashboard = subs.add_parser("dashboard")
    dashboard.add_argument("--workspace", default=".")
    dashboard.add_argument("--watch", action="store_true")
    dashboard.add_argument("--interval", type=float, default=1.0)
    return parser


def _ide(args: argparse.Namespace) -> int:
    from .ide_protocol import local_handler, serve
    from .local_agent import resolve_local_config

    args.task = []
    return serve(local_handler(LocalJarvis(resolve_local_config(args))))


def _proof(args: argparse.Namespace) -> int:
    target = proof_path(Path(args.workspace).expanduser().resolve(), args.run_id)
    if not target.is_file():
        raise FileNotFoundError(f"proof not found: {target}")
    print(target.read_text(encoding="utf-8"))
    return 0


def _permissions(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    policy = PermissionPolicy(workspace)
    print(
        json.dumps(
            {
                "trusted_file": str(trusted_permissions_path()),
                "project_file": str(workspace / ".jarvis" / "permissions.toml"),
                "allow": sorted(policy.allow),
                "ask": sorted(policy.ask),
                "deny": sorted(policy.deny),
                "ignored_project_allow": sorted(policy.ignored_project_allow),
                "default": "ask for mutations; allow read-only",
                "project_policy": "restrict-only; repository allow entries cannot broaden privileges",
                "plan_mode": "all mutations denied",
            },
            indent=2,
        )
    )
    return 0


def _trust(args: argparse.Namespace) -> int:
    workspace = Path(args.workspace).expanduser().resolve()
    if args.revoke:
        path = untrust_workspace(workspace)
        state = False
    elif args.status:
        path = trust_file()
        state = is_workspace_trusted(workspace)
    else:
        path = trust_workspace(workspace)
        state = True
    print(
        json.dumps(
            {
                "workspace": str(workspace),
                "trusted": state,
                "trust_file": str(path),
                "effect": (
                    "project-local executable configuration such as hooks may run"
                    if state
                    else "project-local executable configuration is disabled"
                ),
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "cloud":
        print(
            "Error: AI Stack cloud integration has been removed. "
            "Jarvis connects directly to jarvis-inference.",
            file=sys.stderr,
        )
        return 2
    commands = {"ide", "proof", "permissions", "trust", "dashboard"}
    if argv and argv[0] in commands:
        try:
            args = _parser().parse_args(argv)
            if args.command == "ide":
                return _ide(args)
            if args.command == "proof":
                return _proof(args)
            if args.command == "permissions":
                return _permissions(args)
            if args.command == "trust":
                return _trust(args)
            if args.command == "dashboard":
                if args.watch:
                    watch_dashboard(args.workspace, args.interval)
                else:
                    print(render_dashboard(args.workspace))
                return 0
        except (
            APIError,
            FileNotFoundError,
            KeyError,
            OSError,
            PermissionError,
            RuntimeError,
            TimeoutError,
            ValueError,
        ) as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1

    from .v07_main import main as previous

    return previous(argv)
