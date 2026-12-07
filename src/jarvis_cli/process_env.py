"""Environment minimization for untrusted agent-executed subprocesses.

The scrubbing algorithm lives in jarvis_core.env.scrub_secret_env
(promoted in Core 0.21.0); this module keeps Jarvis's allowlist-variable
convention on top of it.
"""

from __future__ import annotations

import os

from jarvis_core import env_list, scrub_secret_env


def sanitized_subprocess_env(
    allow_variable: str = "JARVIS_COMMAND_ENV_ALLOW",
) -> dict[str, str]:
    """Return the host environment minus credentials by default.

    ``allow_variable`` names a comma-separated, explicit user override for
    variables that a trusted child process genuinely needs.
    """
    allowed = set(env_list(allow_variable))
    result = scrub_secret_env(os.environ, allow=allowed)
    # The allowlist configuration itself does not belong in child processes.
    result.pop(allow_variable, None)
    return result
