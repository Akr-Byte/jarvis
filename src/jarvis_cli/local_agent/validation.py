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
from ._common import Any, _JSON_TYPE_MAP


def validate_tool_arguments(
    name: str, arguments: dict[str, Any], tool_schemas: list[dict[str, Any]]
) -> None:
    """Validate tool-call arguments against the tool's JSON schema.

    Small models frequently emit malformed tool calls (missing required keys,
    wrong types). Raising a schema-specific error lets the caller recover with
    a targeted re-ask instead of executing broken calls.
    """
    schema = next((tool for tool in tool_schemas if tool.get("name") == name), None)
    if schema is None:
        raise ValueError(f"unknown tool {name!r}")
    parameters = schema.get("parameters") or {}
    properties = parameters.get("properties") or {}
    required = list(parameters.get("required") or [])
    missing = [key for key in required if key not in arguments]
    if missing:
        raise ValueError(f"missing required argument(s): {', '.join(missing)}")
    for key, value in arguments.items():
        spec = properties.get(key)
        if not isinstance(spec, dict):
            continue  # allow extra keys; schemas stay permissive
        expected = spec.get("type")
        if isinstance(expected, str) and expected in _JSON_TYPE_MAP:
            allowed = _JSON_TYPE_MAP[expected]
            if not isinstance(value, allowed) or (
                expected in {"number", "integer"} and isinstance(value, bool)
            ):
                raise ValueError(
                    f"argument {key!r} must be type {expected}, "
                    f"got {type(value).__name__}"
                )
        if isinstance(value, dict) and isinstance(spec.get("required"), list):
            sub_missing = [k for k in spec["required"] if k not in value]
            if sub_missing:
                raise ValueError(
                    f"argument {key!r} is missing required key(s): "
                    f"{', '.join(sub_missing)}"
                )


DEFAULT_ALLOWED_COMMANDS = {
    "git",
    "pytest",
    "python",
    "python3",
    "npm",
    "node",
    "make",
    "mypy",
    "ruff",
    "black",
    "flake8",
    "rg",
}
MUTATING_GIT_SUBCOMMANDS = {
    "add",
    "am",
    "apply",
    "branch",
    "checkout",
    "cherry-pick",
    "clean",
    "commit",
    "merge",
    "mv",
    "pull",
    "push",
    "rebase",
    "reset",
    "restore",
    "revert",
    "rm",
    "stash",
    "switch",
    "tag",
}
