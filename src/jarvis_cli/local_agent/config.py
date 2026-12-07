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
from ._common import (
    APIError,
    Any,
    Path,
    classify_request,
    dataclass,
    jarvis_config,
    load_profiles,
    re,
    select_calibrated,
)


@dataclass(frozen=True)
class LocalConfig:
    provider: str
    model: str
    api_key: str
    base_url: str
    workspace: Path
    allow_edits: bool = True
    accept_edits: bool = False
    accept_commands: bool = False
    max_steps: int = 30
    timeout: float = 180.0
    # Run-scoped wall-clock deadline (CLI-11); --timeout above only bounds a
    # single model call, so without this a 30-step run can legally run for hours.
    run_timeout_seconds: float = 3600.0
    multi_agent: bool = False
    max_input_tokens: int = 16_000
    max_output_tokens: int = 6_000
    think: bool = False
    # Stream tokens live to stderr while the agent runs (single-agent mode).
    stream: bool = False


def _max_steps_cap() -> int:
    """Hard upper bound on ``--max-steps`` (CLI-11).

    The cap exists so a confused model cannot spin indefinitely, but it was
    previously silent and undocumented, so advice to "raise --max-steps"
    failed above 100. Set ``JARVIS_MAX_STEPS_CAP`` to raise it deliberately.
    """
    return max(1, jarvis_config.env_int("JARVIS_MAX_STEPS_CAP", 100))


def resolve_local_config(args: Any) -> LocalConfig:
    requested_model = (
        getattr(args, "model", None)
        or jarvis_config.getenv("JARVIS_MODEL")
        or "qwen3-30b-a3b-q6"
    )
    profile = None
    profiles = load_profiles()
    profile_names = {item.name for item in profiles.list()}
    if requested_model in {None, "auto"} or requested_model in profile_names:
        try:
            profile = (
                select_calibrated(
                    profiles,
                    task=getattr(args, "routing_task", "code"),
                    required=("tool_calling",),
                )
                if requested_model in {None, "auto"}
                else profiles.select(
                    preferred=requested_model,
                    required=("tool_calling",),
                )
            )
        except LookupError:
            if requested_model == "auto" or requested_model in profile_names:
                raise APIError(
                    "No selected model profile supports tool calling. Configure "
                    "~/.config/jarvis/models.toml or pass a model identifier."
                ) from None
    provider = (
        (profile.provider if profile else None)
        or getattr(args, "provider", None)
        or jarvis_config.getenv("JARVIS_PROVIDER")
        or "openai"
    ).lower()
    if provider != "openai":
        raise APIError(
            "Jarvis only supports direct OpenAI-compatible jarvis-inference access. "
            "Configure INFERENCE_BASE_URL and INFERENCE_API_KEY."
        )
    if profile and profile.provider.lower() != "openai":
        raise APIError(
            "External provider profiles are not supported. Jarvis must use "
            "jarvis-inference directly."
        )

    model = profile.model if profile else requested_model
    if not model:
        raise APIError("No model configured. Pass --model or set JARVIS_MODEL.")

    base_url = (
        getattr(args, "base_url", None)
        or jarvis_config.getenv("INFERENCE_BASE_URL", "").strip()
    )
    api_key = jarvis_config.getenv("INFERENCE_API_KEY", "").strip()

    if not base_url:
        raise APIError(
            "No inference endpoint configured. Set INFERENCE_BASE_URL "
            "(for example, http://192.168.1.113:8080/v1)."
        )
    if not api_key:
        raise APIError("No inference API key configured. Set INFERENCE_API_KEY.")

    workspace_value = getattr(args, "local_workspace", None) or getattr(
        args, "workspace", None
    )
    workspace = Path(workspace_value or Path.cwd()).expanduser().resolve()
    if not workspace.is_dir():
        raise APIError(f"Local workspace is not a directory: {workspace}")
    return LocalConfig(
        provider=provider,
        model=model,
        api_key=api_key,
        base_url=base_url.rstrip("/"),
        workspace=workspace,
        allow_edits=bool(args.write),
        accept_edits=bool(args.accept_edits),
        accept_commands=bool(getattr(args, "accept_commands", False)),
        max_steps=max(1, min(int(args.max_steps), _max_steps_cap())),
        timeout=max(10.0, float(args.timeout)),
        run_timeout_seconds=max(
            0.0, jarvis_config.env_float("JARVIS_RUN_TIMEOUT_SECONDS", 3600.0)
        ),
        multi_agent=bool(
            getattr(args, "multi_agent", False)
            or jarvis_config.env_flag("JARVIS_MULTI_AGENT")
            or (
                jarvis_config.env_flag("JARVIS_ADAPTIVE_AGENTS")
                and classify_request(
                    str(getattr(args, "task", "") or "")
                ).needs_multi_agent
            )
        ),
        max_input_tokens=max(
            4_000, jarvis_config.env_int("JARVIS_MAX_INPUT_TOKENS", 48000)
        ),
        max_output_tokens=max(
            1_000, jarvis_config.env_int("JARVIS_MAX_OUTPUT_TOKENS", 24000)
        ),
        # Qwen3-family thinking mode is unusable on CPU (burns ~3k tokens of
        # budget per turn with no answer). Opt in explicitly via JARVIS_THINK.
        think=jarvis_config.env_flag("JARVIS_THINK"),
        stream=bool(getattr(args, "stream", False))
        or jarvis_config.env_flag("JARVIS_STREAM"),
    )


_WEB_REQUIRED = re.compile(
    r"\b(?:current|currently|latest|today|news|weather|price|schedule|"
    r"google|search (?:the )?web|find online|look up|verify online)\b",
    re.IGNORECASE,
)
