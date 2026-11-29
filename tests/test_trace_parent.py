"""CLI requests carry validated W3C trace context to AI Stack."""

from __future__ import annotations

from jarvis_cli.client import AgentClient
from jarvis_cli.tracing import safe_traceparent, traceparent_for

TRACEPARENT = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"


class _Response:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _n=0):
        return b"{}"


def _opener():
    captured = {}

    def opener(request, *, timeout):
        captured["headers"] = {
            key.lower(): value for key, value in request.header_items()
        }
        captured["timeout"] = timeout
        return _Response()

    return opener, captured


def test_client_sends_stable_trace_id_with_unique_spans():
    opener, captured = _opener()
    client = AgentClient(
        "http://agent.test", "secret", opener=opener, trace_seed="task-7"
    )

    client.health()
    first = captured["headers"]
    client.health()
    second = captured["headers"]

    assert first["traceparent"] != second["traceparent"]
    assert first["traceparent"].split("-")[1] == second["traceparent"].split("-")[1]
    assert first["x-correlation-id"] == "task-7"
    assert safe_traceparent(first["traceparent"]) == first["traceparent"]


def test_client_honors_valid_explicit_traceparent_and_drops_unsafe_values():
    opener, captured = _opener()
    client = AgentClient(
        "http://agent.test",
        "secret",
        opener=opener,
        trace_seed="task-7",
        traceparent=TRACEPARENT.upper(),
    )

    client.health()
    assert captured["headers"]["traceparent"] == TRACEPARENT

    client._traceparent = "00-abc-00f067aa0ba902b7-01\r\ninjected"
    client.health()
    assert safe_traceparent(captured["headers"]["traceparent"])
    assert (
        captured["headers"]["traceparent"].split("-")[1]
        == traceparent_for("task-7").split("-")[1]
    )


def test_create_run_can_send_idempotency_key():
    opener, captured = _opener()
    client = AgentClient(
        "http://agent.test", "secret", opener=opener, trace_seed="task-7"
    )

    client.create_run(
        "ship it",
        workspace="/workspace/repo",
        conversation_id="conv-1",
        allow_write=False,
        idempotency_key="idem-7",
    )

    assert captured["headers"]["x-idempotency-key"] == "idem-7"
    assert captured["headers"]["traceparent"]


def test_safe_traceparent_rejects_malformed_values():
    for value in (
        None,
        "",
        TRACEPARENT + "-extra",
        "ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01",
        "00-00000000000000000000000000000000-00f067aa0ba902b7-01",
        "00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01",
    ):
        assert safe_traceparent(value) is None
