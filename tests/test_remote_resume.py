from __future__ import annotations

import json
import os
import stat
from typing import Any

from jarvis_cli.client import AgentClient, RemoteRunState


class FakeResponse:
    def __init__(self, body: bytes, headers: dict[str, str] | None = None) -> None:
        self.body = body
        self.headers = headers or {}

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def read(self, _limit: int = -1) -> bytes:
        return self.body


def test_run_state_survives_process_boundary(tmp_path) -> None:
    state = RemoteRunState(
        run_id="run-123",
        client_id="terminal-1",
        cursor=7,
        idempotency_key="idem-1",
    )
    path = tmp_path / "nested" / "run.json"

    state.save(path)
    restored = RemoteRunState.load(path)

    assert restored == state
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_resume_run_replays_from_saved_cursor_and_persists_progress(tmp_path) -> None:
    client = AgentClient("http://agent.test", "secret")
    seen: dict[str, Any] = {}
    state = RemoteRunState(run_id="run-123", client_id="terminal-1", cursor=2)

    def stream_events(run_id: str, *, after: int, client_id: str | None):
        seen.update(run_id=run_id, after=after, client_id=client_id)
        return iter([{"id": 2, "type": "status"}, {"id": 7, "type": "delta"}])

    client.stream_events = stream_events  # type: ignore[method-assign]
    client.get_run = lambda run_id: {"id": run_id, "status": "completed"}  # type: ignore[method-assign]
    path = tmp_path / "resume.json"
    state.save(path)

    result = client.resume_run(RemoteRunState.load(path), persist_to=path)

    assert seen == {"run_id": "run-123", "after": 2, "client_id": "terminal-1"}
    assert result["run"]["status"] == "completed"
    assert result["state"].cursor == 7
    assert RemoteRunState.load(path).cursor == 7


def test_create_run_does_not_require_local_inference_credentials(monkeypatch) -> None:
    for name in ("INFERENCE_API_KEY", "INFERENCE_BASE_URL", "JARVIS_API_KEY"):
        monkeypatch.delenv(name, raising=False)
    captured: dict[str, Any] = {}

    def opener(request, timeout):
        captured["headers"] = dict(request.header_items())
        captured["body"] = request.data
        return FakeResponse(
            b'{"run_id":"run-9","status":"queued","client_id":"terminal-9"}'
        )

    client = AgentClient("http://agent.test", "remote-secret", opener=opener)
    created = client.create_run(
        "inspect",
        workspace="/workspace",
        conversation_id="conversation",
        allow_write=False,
        client_id="terminal-9",
        idempotency_key="idem-9",
    )
    state = client.run_state(created, idempotency_key="idem-9")

    headers = {name.lower(): value for name, value in captured["headers"].items()}
    assert "INFERENCE_API_KEY" not in os.environ
    assert headers["authorization"] == "Bearer remote-secret"
    assert headers["x-idempotency-key"] == "idem-9"
    assert json.loads(captured["body"])["client_id"] == "terminal-9"
    assert state == RemoteRunState("run-9", "terminal-9", 0, "idem-9")
