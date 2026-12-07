"""Standalone local coding-agent runtime.

The agent loop and tools execute on the user's computer; only model requests
leave the machine. This module intentionally uses the standard library so the
CLI remains independently installable without Docker or the server package.
"""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

import json
import os
import re
import shlex
import subprocess
import sys
import time
from contextvars import ContextVar
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from jarvis_core import (
    InferenceClient,
    InferenceClientError,
    InferenceConfig,
    AgentResult,
    ArtifactResolver,
    MemoryArtifactStore,
    SelectiveOrchestrator,
    VerificationStatus,
    VerificationVerdict,
    default_prompt_registry,
    TokenBudget,
    TokenLedger,
    TraceRecorder,
    Usage,
    ProviderPool,
    IdempotencyLedger,
    classify_failure,
    compact_messages,
    summarize_tool_result,
)
from jarvis_core.tokens import BudgetExceeded, estimate_tokens

from jarvis_cli import __version__
from jarvis_cli.client import APIError
from jarvis_cli.mcp_registry import call_configured_tool
from jarvis_cli.process_env import sanitized_subprocess_env
from jarvis_cli.profiles import load_profiles, select_calibrated
from jarvis_cli.provider_messages import to_anthropic, to_openai
from jarvis_cli.quality_runtime import classify_request
from jarvis_cli.repository_map import build_repository_map


from ._common import APIError, Path, subprocess
from .agent_loop import run_local_agent
from .config import LocalConfig
from .tools import LocalTools, _workspace_patch_stack


def _reverse_patch(root: Path, patch: str, *, flag: str = "--reverse") -> None:
    """Apply `patch` in reverse to `root`, raising APIError on failure."""
    check = subprocess.run(
        ["git", "apply", flag, "--check", "-"],
        cwd=root,
        input=patch,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if check.returncode:
        raise APIError(
            "The workspace changed after the Jarvis patch; automatic undo is unsafe."
        )
    applied = subprocess.run(
        ["git", "apply", flag, "-"],
        cwd=root,
        input=patch,
        text=True,
        capture_output=True,
        timeout=30,
        check=False,
    )
    if applied.returncode:
        raise APIError(f"Undo failed: {applied.stderr.strip()}")


def undo_last_patch(workspace: str | Path) -> str:
    """Reverse the most recent Jarvis patch (CLI-12: patches form a stack)."""
    root = Path(workspace).expanduser().resolve()
    stack = _workspace_patch_stack(root)
    stack_files = sorted(
        (p for p in stack.glob("*.patch") if p.stem.isdigit()),
        key=lambda p: int(p.stem),
    )

    if stack_files:
        # Newest index last; reverse the newest, pop it, keep older ones so a
        # follow-up `jarvis undo` walks back through successive applies.
        newest = stack_files[-1]
        patch = newest.read_text(encoding="utf-8")
        _reverse_patch(root, patch)
        newest.unlink(missing_ok=True)
        remaining = len(stack_files) - 1
        suffix = f" {remaining} earlier patch(es) remain undoable." if remaining else ""
        return f"The most recent Jarvis patch was reversed.{suffix}"

    # Backward compatibility: single-patch workspaces predating the stack.
    metadata = subprocess.run(
        ["git", "rev-parse", "--git-path", "jarvis-last.patch"],
        cwd=root,
        text=True,
        capture_output=True,
        timeout=10,
        check=False,
    )
    if metadata.returncode == 0:
        legacy = Path(metadata.stdout.strip())
        if not legacy.is_absolute():
            legacy = root / legacy
        if legacy.is_file():
            patch = legacy.read_text(encoding="utf-8")
            _reverse_patch(root, patch)
            legacy.unlink(missing_ok=True)
            return "The most recent Jarvis patch was reversed."
    raise APIError("No Jarvis patch is available to undo.")


def interactive_approval(description: str) -> bool:
    try:
        answer = input(f"{description} [y/N]: ").strip().lower()
    except EOFError:
        return False
    return answer in {"y", "yes"}


def run_local_shell(config: LocalConfig) -> int:
    """Interactive standalone Jarvis shell."""

    tools = LocalTools(config, approval=interactive_approval)
    print(f"Jarvis local agent — {config.model}")
    print(f"workspace: {config.workspace}")
    print("type /exit to quit")
    while True:
        try:
            task = input("jarvis> ").strip()
        except EOFError:
            print()
            return 0
        except KeyboardInterrupt:
            print()
            continue
        if not task:
            continue
        if task in {"/exit", "/quit"}:
            return 0
        try:
            print(run_local_agent(task, config, tools=tools))
        except KeyboardInterrupt:
            print("\nInterrupted.")
        except APIError as exc:
            print(f"Error: {exc}")
