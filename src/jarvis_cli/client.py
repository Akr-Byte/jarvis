"""Small standard-library HTTP client for the agent Runs API."""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

import json
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from jarvis_core.protocol import CORRELATION_ID_HEADER, IDEMPOTENCY_KEY_HEADER

from . import __version__
from .protocol import (
    PROTOCOL_HEADER,
    PROTOCOL_VERSION,
    ProtocolError,
    validate_capabilities,
    validate_event,
)
from .tracing import TRACE_PARENT_HEADER, safe_traceparent, traceparent_for


class APIError(RuntimeError):
    """A useful error returned by the agent service or transport."""


@dataclass
class RemoteRunState:
    """Resumable handle for one durable AI Stack run.

    The cursor is the last observed SSE event id, not the next one; AI Stack
    replays inclusive of ``after`` and de-duplicates by event id. Keeping the
    foreground lease id and idempotency key with the cursor lets a different
    process adopt the same run after a disconnect without submitting it again.
    """

    run_id: str
    client_id: str | None = None
    cursor: int = 0
    idempotency_key: str | None = None

    def __post_init__(self) -> None:
        if not self.run_id:
            raise ValueError("run_id is required")
        if self.cursor < 0:
            raise ValueError("cursor cannot be negative")

    def advance(self, events: list[dict[str, Any]]) -> None:
        for event in events:
            raw_id = event.get("id")
            if raw_id is None:
                continue
            try:
                event_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            self.cursor = max(self.cursor, event_id)

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "client_id": self.client_id,
            "cursor": self.cursor,
            "idempotency_key": self.idempotency_key,
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> RemoteRunState:
        return cls(
            run_id=str(value["run_id"]),
            client_id=value.get("client_id"),
            cursor=int(value.get("cursor", 0)),
            idempotency_key=value.get("idempotency_key"),
        )

    def save(self, path: str | Path) -> Path:
        target = Path(path).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(self.to_dict(), handle, sort_keys=True)
        return target

    @classmethod
    def load(cls, path: str | Path) -> RemoteRunState:
        with Path(path).expanduser().open(encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


MAX_SSE_EVENT_BYTES = max(
    16_384,
    int(jarvis_config.getenv("JARVIS_MAX_SSE_EVENT_BYTES", "1048576")),
)
MAX_HTTP_RESPONSE_BYTES = max(
    65_536,
    int(jarvis_config.getenv("JARVIS_MAX_HTTP_RESPONSE_BYTES", "4194304")),
)


class AgentClient:
    def __init__(
        self,
        base_url: str,
        api_key: str,
        *,
        timeout: float = 30,
        stream_timeout: float = 90,
        opener=urlopen,
        trace_seed: str | None = None,
        traceparent: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self.stream_timeout = stream_timeout
        self._opener = opener
        # One trace per CLI session; each request gets its own span. Callers
        # can pin the seed to a task id so retries across processes stitch.
        self._trace_seed = trace_seed or uuid.uuid4().hex
        self._traceparent = traceparent
        self._cloudflare_access_client_id = jarvis_config.getenv(
            "CLOUDFLARE_ACCESS_CLIENT_ID"
        )
        self._cloudflare_access_client_secret = jarvis_config.getenv(
            "CLOUDFLARE_ACCESS_CLIENT_SECRET"
        )
        self._capabilities: dict[str, Any] | None = None

    def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        extra_headers: dict[str, str] | None = None,
    ):
        body = None
        headers = {
            "Accept": "application/json",
            "User-Agent": f"jarvis-agent-cli/{__version__}",
            "Authorization": f"Bearer {self.api_key}",
            PROTOCOL_HEADER: str(PROTOCOL_VERSION),
            CORRELATION_ID_HEADER: self._trace_seed,
        }
        trace_context = traceparent_for(self._trace_seed, explicit=self._traceparent)
        if trace_context:
            headers[TRACE_PARENT_HEADER] = trace_context
        if extra_headers:
            headers.update(extra_headers)
        if self._cloudflare_access_client_id or self._cloudflare_access_client_secret:
            if not (
                self._cloudflare_access_client_id
                and self._cloudflare_access_client_secret
            ):
                raise APIError(
                    "Both CLOUDFLARE_ACCESS_CLIENT_ID and "
                    "CLOUDFLARE_ACCESS_CLIENT_SECRET must be configured together."
                )
            if not self.base_url.lower().startswith("https://"):
                raise APIError(
                    "Cloudflare Access service tokens require an HTTPS "
                    "AI_STACK_BASE_URL."
                )
            headers["CF-Access-Client-Id"] = self._cloudflare_access_client_id
            headers["CF-Access-Client-Secret"] = self._cloudflare_access_client_secret
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            headers=headers,
            method=method,
        )
        try:
            return self._opener(
                request,
                timeout=self.timeout if timeout is None else timeout,
            )
        except HTTPError as exc:
            try:
                raw = exc.read(MAX_HTTP_RESPONSE_BYTES + 1)[
                    :MAX_HTTP_RESPONSE_BYTES
                ].decode(errors="replace")
                parsed = json.loads(raw)
                detail = parsed.get("detail", raw)
            except (AttributeError, json.JSONDecodeError):
                detail = str(exc)
            raise APIError(f"{exc.code} {detail}") from exc
        except URLError as exc:
            raise APIError(f"Could not reach {self.base_url}: {exc.reason}") from exc
        except (HTTPException, OSError, TimeoutError) as exc:
            raise APIError(
                f"Request to {self.base_url} was interrupted: {exc}"
            ) from exc

    def request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        extra_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        with self._request(
            method, path, payload, extra_headers=extra_headers
        ) as response:
            raw_bytes = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
        if len(raw_bytes) > MAX_HTTP_RESPONSE_BYTES:
            raise APIError(
                f"Agent response for {path} exceeded the configured "
                f"{MAX_HTTP_RESPONSE_BYTES}-byte safety limit."
            )
        raw = raw_bytes.decode(errors="replace")
        try:
            return json.loads(raw) if raw else {}
        except json.JSONDecodeError as exc:
            raise APIError(f"Agent returned invalid JSON for {path}") from exc

    def health(self) -> dict[str, Any]:
        return self.request("GET", "/health")

    def capabilities(self) -> dict[str, Any]:
        capabilities = self.request("GET", "/capabilities")
        try:
            validate_capabilities(capabilities)
        except ProtocolError as exc:
            raise APIError(str(exc)) from exc
        self._capabilities = capabilities
        return capabilities

    def ensure_compatible(self, *required_features: str) -> None:
        capabilities = self._capabilities or self.capabilities()
        try:
            validate_capabilities(
                capabilities,
                required_features=tuple(required_features),
            )
        except ProtocolError as exc:
            raise APIError(str(exc)) from exc

    def workspaces(self) -> list[str]:
        return list(self.request("GET", "/workspace/choices").get("workspaces", []))

    def default_workspace(self) -> str:
        return str(self.request("GET", "/workspace/default")["workspace"])

    def projects(self) -> list[dict[str, Any]]:
        return list(self.request("GET", "/projects").get("projects", []))

    def create_run(
        self,
        task: str,
        *,
        workspace: str,
        conversation_id: str,
        allow_write: bool,
        project_id: str | None = None,
        client_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "protocol_version": PROTOCOL_VERSION,
            "task": task,
            "workspace": workspace,
            "model": jarvis_config.getenv("JARVIS_MODEL", "qwen3-30b-a3b-q6"),
            "conversation_id": conversation_id,
            "project_id": project_id,
            "allow_write": allow_write,
        }
        if client_id:
            payload["client_id"] = client_id
        extra = {IDEMPOTENCY_KEY_HEADER: idempotency_key} if idempotency_key else None
        return self.request("POST", "/runs", payload, extra_headers=extra)

    @staticmethod
    def run_state(
        created: dict[str, Any],
        *,
        idempotency_key: str | None = None,
    ) -> RemoteRunState:
        """Build a resumable handle from a successful ``create_run`` response."""
        return RemoteRunState(
            run_id=str(created["run_id"]),
            client_id=created.get("client_id"),
            idempotency_key=idempotency_key,
        )

    def resume_run(
        self,
        state: RemoteRunState | str | dict[str, Any],
        *,
        persist_to: str | Path | None = None,
    ) -> dict[str, Any]:
        """Replay events from a saved cursor and return the refreshed run.

        The caller does not need the original process, endpoint credentials, or
        request body. AI Stack owns the durable run; this client only presents
        its lease id and last-seen event id.
        """
        if isinstance(state, str):
            run_state = RemoteRunState(run_id=state)
        elif isinstance(state, dict):
            run_state = RemoteRunState.from_dict(state)
        else:
            run_state = state
        events = list(
            self.stream_events(
                run_state.run_id,
                after=run_state.cursor,
                client_id=run_state.client_id,
            )
        )
        run = self.get_run(run_state.run_id)
        run_state.advance(events)
        if persist_to is not None:
            run_state.save(persist_to)
        return {"run": run, "events": events, "state": run_state}

    def get_run(self, run_id: str) -> dict[str, Any]:
        return self.request("GET", f"/runs/{quote(run_id, safe='')}")

    def list_runs(self, limit: int = 20) -> list[dict[str, Any]]:
        query = urlencode({"limit": limit})
        return list(self.request("GET", f"/runs?{query}").get("runs", []))

    def action(self, run_id: str, action: str) -> dict[str, Any]:
        if action not in {"approve", "discard", "cancel"}:
            raise ValueError(f"Unsupported run action: {action}")
        return self.request(
            "POST",
            f"/runs/{quote(run_id, safe='')}/{action}",
        )

    def stream_events(
        self,
        run_id: str,
        *,
        after: int = 0,
        client_id: str | None = None,
    ) -> Iterator[dict[str, Any]]:
        query_values: dict[str, str | int] = {"after": after}
        if client_id:
            query_values["client_id"] = client_id
        query = urlencode(query_values)
        response = self._request(
            "GET",
            f"/runs/{quote(run_id, safe='')}/events?{query}",
            timeout=self.stream_timeout,
        )
        data_lines: list[str] = []
        buffered_bytes = 0
        try:
            try:
                if hasattr(response, "readline"):

                    def response_lines():
                        while True:
                            raw = response.readline(MAX_SSE_EVENT_BYTES + 1)
                            if not raw:
                                return
                            if len(raw) > MAX_SSE_EVENT_BYTES:
                                raise APIError(
                                    "Agent SSE line exceeded the configured "
                                    f"{MAX_SSE_EVENT_BYTES}-byte safety limit."
                                )
                            yield raw

                    lines = response_lines()
                else:
                    lines = iter(response)
                for raw_line in lines:
                    line = raw_line.decode(errors="replace").rstrip("\r\n")
                    if not line:
                        if data_lines:
                            raw_data = "\n".join(data_lines)
                            data_lines.clear()
                            buffered_bytes = 0
                            try:
                                event = json.loads(raw_data)
                                validate_event(event)
                                yield event
                            except json.JSONDecodeError as exc:
                                raise APIError(
                                    "Agent returned an invalid SSE event"
                                ) from exc
                        continue
                    if line.startswith("data:"):
                        data = line[5:].lstrip()
                        buffered_bytes += len(data.encode("utf-8"))
                        if buffered_bytes > MAX_SSE_EVENT_BYTES:
                            raise APIError(
                                "Agent event exceeded the configured "
                                f"{MAX_SSE_EVENT_BYTES}-byte safety limit. "
                                "Increase JARVIS_MAX_SSE_EVENT_BYTES only for "
                                "a trusted server."
                            )
                        data_lines.append(data)
                if data_lines:
                    try:
                        event = json.loads("\n".join(data_lines))
                        validate_event(event)
                        yield event
                    except json.JSONDecodeError as exc:
                        raise APIError("Agent returned an invalid SSE event") from exc
            except ProtocolError as exc:
                raise APIError(str(exc)) from exc
            except (HTTPException, OSError, TimeoutError) as exc:
                raise APIError(f"Run event stream was interrupted: {exc}") from exc
        finally:
            response.close()
