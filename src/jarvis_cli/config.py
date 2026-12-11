"""Single source of truth for Jarvis CLI configuration.

Operational tunables are code-controlled constants defined here. The
environment is read only for secrets (API keys / tokens / webhook secrets)
and for deployment infrastructure (base URLs, file locations, terminal,
XDG dirs). A `.env` file, if any, holds secrets only. Everything else in
`jarvis_cli` references this module instead of reading `os` directly.
"""

from __future__ import annotations

import os

from jarvis_core import env_flag as _core_env_flag
from jarvis_core import env_float as _core_env_float
from jarvis_core import env_int as _core_env_int
from jarvis_core import env_list as _core_env_list

# --- accessors (single read point for the environment) -----------------------
# Parsing primitives delegate to jarvis_core.env; the wrappers below preserve
# this module's established empty-value semantics (core helpers treat a set-
# but-empty variable as its own default, these accessors fall back to the
# caller's default).


def getenv(name: str, default: str | None = None) -> str | None:
    return os.environ.get(name, default)


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return _core_env_flag(name, False)


def env_int(
    name: str,
    default: int,
    *,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return _core_env_int(name, default, minimum=minimum, maximum=maximum)


def env_float(
    name: str,
    default: float,
    *,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return _core_env_float(name, default, minimum=minimum, maximum=maximum)


def env_list(name: str, default: str = "") -> list[str]:
    return _core_env_list(name, default)


def secret(name: str, default: str = "") -> str:
    """Read a secret (key/token/password). Secrets live in env / secrets-only `.env`."""
    return (os.environ.get(name, default) or "").strip()


# --- code-controlled operational tunables ------------------------------------
# Defaults for jarvis CLI behavior. Change them in code, not via env.

DEFAULT_PROVIDER = "jarvis-inference"
# Default coding model: the gateway-owned "coding" role on
# jarvis-inference (currently nemotron-30b-a3b on its MoE engine). The
# gateway resolves roles to engines, so model swaps there need no CLI
# change. The "automation" role (small engine, e.g. Newsroom) can be
# selected explicitly via JARVIS_MODEL.
DEFAULT_MODEL = "coding"
DEFAULT_INFERENCE_BASE_URL = "http://127.0.0.1:8080/v1"
DEFAULT_AI_STACK_BASE_URL = "http://127.0.0.1:8000"

MAX_STEPS_CAP = 80
MAX_INPUT_TOKENS = 200_000
MAX_OUTPUT_TOKENS = 8_192
MAX_TEXT_EVENT_CHARS = 4_096
MAX_HTTP_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_MCP_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_SSE_EVENT_BYTES = 1024 * 1024
RUN_TIMEOUT_SECONDS = 600.0

MULTI_AGENT_ENABLED = False
ADAPTIVE_AGENTS_ENABLED = False
DYNAMIC_ESCALATION_ENABLED = False
HYBRID_ROUTING_ENABLED = False
SPECULATIVE_ENABLED = False
STREAM_ENABLED = True
THINK_ENABLED = False
TOKEN_PRESSURE_ENABLED = False
PROOF_GATE_ENABLED = False
PATCH_MINIMIZE_FILES_ENABLED = True
MUTATION_PLAN_PILL_ENABLED = True
LSP_ANALYSIS_ENABLED = True
ALLOW_REMOTE_ESCALATION = False
SANDBOX_ENABLED = True
TRUST_WORKSPACE_ENABLED = False
CLOUD_PRESERVE_WORKSPACES = False
VERBOSE = False

# --- infrastructure (not tunable policy; endpoints/locations) ----------------


def provider() -> str:
    return (
        os.environ.get("JARVIS_PROVIDER", DEFAULT_PROVIDER).strip() or DEFAULT_PROVIDER
    )


def model() -> str:
    return os.environ.get("JARVIS_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL


def inference_base_url() -> str:
    return (
        os.environ.get("INFERENCE_BASE_URL", DEFAULT_INFERENCE_BASE_URL) or ""
    ).rstrip("/")


def inference_api_key() -> str:
    return secret("INFERENCE_API_KEY")
