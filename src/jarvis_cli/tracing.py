"""W3C trace context for the CLI -> AI Stack boundary.

The CLI has no OTel SDK dependency. A stable per-client trace id keeps every
request for one CLI session in the same trace, while each HTTP request gets
its own span id. An explicit inbound ``traceparent`` takes precedence.
"""

from __future__ import annotations

import hashlib
import re
import secrets

TRACE_PARENT_HEADER = "traceparent"
_TRACEPARENT_RE = re.compile(
    r"^(?P<version>[0-9a-eA-E]{2})-"
    r"(?P<trace_id>[0-9a-fA-F]{32})-"
    r"(?P<span_id>[0-9a-fA-F]{16})-"
    r"(?P<flags>[0-9a-fA-F]{2})$"
)


def safe_traceparent(value: str | None) -> str | None:
    """Validate and canonicalize a caller-supplied W3C ``traceparent``."""
    if not value or len(value) != 55:
        return None
    match = _TRACEPARENT_RE.fullmatch(value)
    if match is None:
        return None
    if not int(match.group("trace_id"), 16) or not int(match.group("span_id"), 16):
        return None
    return (
        f"{match.group('version').lower()}-"
        f"{match.group('trace_id').lower()}-"
        f"{match.group('span_id').lower()}-"
        f"{match.group('flags').lower()}"
    )


def traceparent_for(
    trace_seed: str | None, *, explicit: str | None = None
) -> str | None:
    """Return the trace context to send for one HTTP request."""
    provided = safe_traceparent(explicit)
    if provided is not None:
        return provided
    if not trace_seed:
        return None
    trace_id = hashlib.sha256(trace_seed.encode("utf-8")).hexdigest()[:32]
    if not int(trace_id, 16):
        trace_id = "0" * 31 + "1"
    span_id = secrets.token_hex(8)
    if not int(span_id, 16):
        span_id = "0" * 15 + "1"
    return f"00-{trace_id}-{span_id}-01"
