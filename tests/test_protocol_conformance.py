"""Conformance of the Jarvis CLI to the canonical Core protocol v1."""

from __future__ import annotations

import pytest

from jarvis_cli import protocol as cli_protocol
from jarvis_core.protocol import (
    AGENT_PROTOCOL_HEADER,
    AGENT_PROTOCOL_VERSION,
    EVENT_SCHEMA_VERSION,
    extract_capabilities,
)


def test_cli_protocol_constants_match_core():
    assert cli_protocol.PROTOCOL_HEADER == AGENT_PROTOCOL_HEADER
    assert cli_protocol.PROTOCOL_VERSION == AGENT_PROTOCOL_VERSION
    assert cli_protocol.EVENT_SCHEMA_VERSION == EVENT_SCHEMA_VERSION
    assert cli_protocol.MIN_SERVER_PROTOCOL_VERSION == AGENT_PROTOCOL_VERSION
    assert cli_protocol.MAX_SERVER_PROTOCOL_VERSION == AGENT_PROTOCOL_VERSION


def test_capability_validation_accepts_core_shaped_payload():
    capabilities = {
        "protocol": {
            "current": AGENT_PROTOCOL_VERSION,
            "min_cli": AGENT_PROTOCOL_VERSION,
            "max_cli": AGENT_PROTOCOL_VERSION,
        },
        "features": ["durable_events"],
    }
    assert (
        cli_protocol.validate_capabilities(
            capabilities, required_features=("durable_events",)
        )
        is None
    )
    assert extract_capabilities(capabilities)["features"] == ["durable_events"]


def test_capability_validation_rejects_future_server():
    capabilities = {
        "protocol": {
            "current": AGENT_PROTOCOL_VERSION + 1,
            "min_cli": 1,
            "max_cli": 1,
        },
        "features": [],
    }
    with pytest.raises(cli_protocol.ProtocolError):
        cli_protocol.validate_capabilities(capabilities)


def test_event_validation_accepts_current_and_rejects_future():
    assert cli_protocol.validate_event({"schema_version": EVENT_SCHEMA_VERSION}) is None
    with pytest.raises(cli_protocol.ProtocolError):
        cli_protocol.validate_event({"schema_version": EVENT_SCHEMA_VERSION + 1})
