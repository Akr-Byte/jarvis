"""W3C trace context for the CLI -> AI Stack boundary.

Implementation lives in jarvis_core.http_headers (promoted in Core 0.21.0
from this module's original copy, hardened to also reject the reserved
``ff`` version). This module remains as the import shim for existing
callers: a stable per-client trace id keeps every request for one CLI
session in the same trace, while each HTTP request gets its own span id.
An explicit inbound ``traceparent`` takes precedence.
"""

from __future__ import annotations

from jarvis_core import TRACEPARENT_HEADER, safe_traceparent, traceparent_for

__all__ = ["TRACE_PARENT_HEADER", "safe_traceparent", "traceparent_for"]

TRACE_PARENT_HEADER = TRACEPARENT_HEADER
