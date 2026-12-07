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
from jarvis_cli.sandbox import sandbox_command
from jarvis_cli.web import fetch_web, search_web

MAX_RESPONSE_BYTES = 8 * 1024 * 1024
MAX_TOOL_OUTPUT_CHARS = 20_000

_JSON_TYPE_MAP: dict[str, tuple[type, ...]] = {
    "string": (str,),
    "number": (int, float),
    "integer": (int,),
    "boolean": (bool,),
    "array": (list,),
    "object": (dict,),
    "null": (type(None),),
}


__all__ = [
    "APIError",
    "AgentResult",
    "Any",
    "ArtifactResolver",
    "BudgetExceeded",
    "Callable",
    "ContextVar",
    "HTTPError",
    "IdempotencyLedger",
    "InferenceClient",
    "InferenceClientError",
    "InferenceConfig",
    "Iterator",
    "MAX_RESPONSE_BYTES",
    "MAX_TOOL_OUTPUT_CHARS",
    "MemoryArtifactStore",
    "Path",
    "ProviderPool",
    "Request",
    "SelectiveOrchestrator",
    "TokenBudget",
    "TokenLedger",
    "TraceRecorder",
    "URLError",
    "Usage",
    "VerificationStatus",
    "VerificationVerdict",
    "_JSON_TYPE_MAP",
    "__version__",
    "annotations",
    "build_repository_map",
    "call_configured_tool",
    "classify_failure",
    "classify_request",
    "compact_messages",
    "dataclass",
    "default_prompt_registry",
    "estimate_tokens",
    "fetch_web",
    "jarvis_config",
    "json",
    "load_profiles",
    "os",
    "re",
    "replace",
    "sandbox_command",
    "sanitized_subprocess_env",
    "search_web",
    "select_calibrated",
    "shlex",
    "subprocess",
    "summarize_tool_result",
    "sys",
    "time",
    "to_anthropic",
    "to_openai",
    "urlopen",
]
