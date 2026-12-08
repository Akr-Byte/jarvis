import io
import json
from types import SimpleNamespace
from urllib.error import HTTPError

import pytest

from jarvis_core import (
    ArtifactResolver,
    InferenceClientError,
    MemoryArtifactStore,
    TokenBudget,
    TokenLedger,
)

from jarvis_cli import __version__
from jarvis_cli.client import APIError
from jarvis_cli.local_agent import (
    LocalConfig,
    LocalTools,
    ModelProvider,
    _is_ambiguous_inference_timeout,
    _parse_verification_verdict,
    probe_model,
    resolve_local_config,
    run_local_agent,
)


class Response:
    def __init__(self, payload):
        self.payload = json.dumps(payload).encode()
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def read(self, _limit=-1):
        return self.payload


class SSEResponse:
    """Streaming fake: yields SSE data lines for each chunk dict."""

    def __init__(self, chunks):
        lines = []
        for chunk in chunks:
            if isinstance(chunk, str):
                lines.append(chunk.encode())
            else:
                lines.append(f"data: {json.dumps(chunk)}\n".encode())
        lines.append(b"data: [DONE]\n")
        self._lines = lines
        self.headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def __iter__(self):
        return iter(self._lines)

    def read(self, _limit=-1):
        return b"".join(self._lines)


def config(tmp_path, **values):
    defaults = dict(
        provider="openai",
        model="coder",
        api_key="secret",
        base_url="https://model.test/v1",
        workspace=tmp_path,
        allow_edits=False,
        max_steps=5,
    )
    defaults.update(values)
    return LocalConfig(**defaults)


def test_resolve_local_config_requires_endpoint_and_key(monkeypatch, tmp_path):
    for name in (
        "JARVIS_BASE_URL",
        "JARVIS_API_KEY",
        "OPENAI_API_KEY",
        "INFERENCE_BASE_URL",
        "INFERENCE_API_KEY",
    ):
        monkeypatch.delenv(name, raising=False)
    args = SimpleNamespace(
        provider="openai",
        model="coder",
        base_url=None,
        api_key_env=None,
        local_workspace=str(tmp_path),
        workspace=None,
        write=False,
        accept_edits=False,
        max_steps=5,
        timeout=30,
    )
    with pytest.raises(APIError, match="No inference endpoint"):
        resolve_local_config(args)


def test_resolve_local_config_prefers_dedicated_inference_endpoint(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference:8080/v1")
    monkeypatch.setenv("INFERENCE_API_KEY", "inference-secret")
    monkeypatch.setenv("JARVIS_BASE_URL", "http://legacy:8080/v1")
    monkeypatch.setenv("JARVIS_API_KEY", "legacy-secret")
    args = SimpleNamespace(
        provider="openai",
        model="coder",
        base_url=None,
        api_key_env=None,
        local_workspace=str(tmp_path),
        workspace=None,
        write=False,
        accept_edits=False,
        max_steps=5,
        timeout=30,
    )
    config = resolve_local_config(args)
    assert config.base_url == "http://inference:8080/v1"
    assert config.api_key == "inference-secret"


def test_resolve_local_config_ignores_legacy_api_keys(monkeypatch, tmp_path):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference:8080/v1")
    monkeypatch.delenv("INFERENCE_API_KEY", raising=False)
    monkeypatch.setenv("JARVIS_API_KEY", "legacy-secret")
    monkeypatch.setenv("OPENAI_API_KEY", "legacy-openai-secret")
    args = SimpleNamespace(
        provider="openai",
        model="qwen3-30b-a3b-q6",
        base_url=None,
        local_workspace=str(tmp_path),
        workspace=None,
        write=False,
        accept_edits=False,
        max_steps=5,
        timeout=30,
    )

    with pytest.raises(APIError, match="Set INFERENCE_API_KEY"):
        resolve_local_config(args)


def test_local_agent_defaults_are_bounded_and_multi_agent_is_opt_in(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference:8080/v1")
    monkeypatch.setenv("INFERENCE_API_KEY", "inference-secret")
    monkeypatch.delenv("JARVIS_MULTI_AGENT", raising=False)
    monkeypatch.delenv("JARVIS_ADAPTIVE_AGENTS", raising=False)
    args = SimpleNamespace(
        provider="openai",
        model="coder",
        base_url=None,
        api_key_env=None,
        local_workspace=str(tmp_path),
        workspace=None,
        write=False,
        accept_edits=False,
        max_steps=20,
        timeout=30,
        task="inspect one function",
        multi_agent=False,
    )

    resolved = resolve_local_config(args)

    assert resolved.max_input_tokens == 48_000
    assert resolved.max_output_tokens == 24_000
    assert resolved.multi_agent is False


def test_explicit_multi_agent_override_is_preserved(monkeypatch, tmp_path):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference:8080/v1")
    monkeypatch.setenv("INFERENCE_API_KEY", "inference-secret")
    monkeypatch.setenv("JARVIS_MULTI_AGENT", "true")
    args = SimpleNamespace(
        provider="openai",
        model="coder",
        base_url=None,
        api_key_env=None,
        local_workspace=str(tmp_path),
        workspace=None,
        write=False,
        accept_edits=False,
        max_steps=20,
        timeout=30,
        task="quick check",
        multi_agent=False,
    )
    assert resolve_local_config(args).multi_agent is True


def test_ambiguous_inference_timeout_is_not_retried():
    timeout = InferenceClientError(
        "Could not reach inference endpoint: read timed out", retryable=True
    )
    gateway_timeout = InferenceClientError(
        "Inference endpoint returned HTTP 504", status_code=504, retryable=False
    )

    assert _is_ambiguous_inference_timeout(timeout) is True
    assert _is_ambiguous_inference_timeout(gateway_timeout) is True
    assert (
        _is_ambiguous_inference_timeout(ConnectionError("connection refused")) is False
    )


def test_openai_provider_sends_tools_and_normalizes_call(tmp_path):
    captured = {}

    def opener(request, timeout):
        captured["request"] = request
        return SSEResponse(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call-1",
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path":"README.md"}',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                },
                {"choices": [{"delta": {}, "finish_reason": "tool_calls"}]},
            ]
        )

    provider = ModelProvider(config(tmp_path), opener=opener)
    _text, calls, _raw = provider.complete(
        [{"role": "user", "content": "inspect"}],
        [
            {
                "name": "read_file",
                "description": "read",
                "parameters": {"type": "object"},
            }
        ],
    )

    assert calls == [
        {
            "id": "call-1",
            "name": "read_file",
            "arguments": {"path": "README.md"},
        }
    ]
    request = captured["request"]
    assert request.full_url == "https://model.test/v1/chat/completions"
    assert request.get_header("Authorization") == "Bearer secret"
    assert request.get_header("User-agent") == f"jarvis-agent-cli/{__version__}"
    assert request.get_header("Accept") == "text/event-stream"
    sent = json.loads(request.data)
    assert sent["tools"][0]["type"] == "function"
    assert sent["stream"] is True
    assert sent["stream_options"]["include_usage"] is True


def test_openai_provider_accepts_decoded_tool_arguments_and_missing_id(tmp_path):
    # Streaming fragments always carry arguments as JSON strings; the
    # assembly path accepts them and generates an id when the provider
    # omits one.
    def opener(_request, timeout):
        return SSEResponse(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path": "README.md"}',
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        )

    provider = ModelProvider(config(tmp_path), opener=opener)
    _text, calls, _raw = provider.complete(
        [{"role": "user", "content": "inspect"}],
        [
            {
                "name": "read_file",
                "description": "read",
                "parameters": {"type": "object"},
            }
        ],
    )

    assert calls == [
        {
            "id": "jarvis-tool-1",
            "name": "read_file",
            "arguments": {"path": "README.md"},
        }
    ]


def test_openai_provider_reports_malformed_tool_arguments_actionably(tmp_path):
    def opener(_request, timeout):
        return SSEResponse(
            [
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "call-1",
                                        "function": {
                                            "name": "read_file",
                                            "arguments": "{not-json",
                                        },
                                    }
                                ]
                            }
                        }
                    ]
                }
            ]
        )

    provider = ModelProvider(config(tmp_path), opener=opener)
    with pytest.raises(APIError, match="malformed tool call.*coder"):
        provider.complete(
            [{"role": "user", "content": "inspect"}],
            [
                {
                    "name": "read_file",
                    "description": "read",
                    "parameters": {"type": "object"},
                }
            ],
        )


def test_anthropic_provider_uses_native_messages_api(tmp_path):
    captured = {}

    def opener(request, timeout):
        captured["request"] = request
        return Response({"content": [{"type": "text", "text": "done"}]})

    provider = ModelProvider(
        config(
            tmp_path,
            provider="anthropic",
            base_url="https://api.anthropic.test",
        ),
        opener=opener,
    )
    text, calls, _raw = provider.complete(
        [
            {"role": "system", "content": "policy"},
            {"role": "user", "content": "inspect"},
        ],
        [],
    )

    assert text == "done"
    assert calls == []
    request = captured["request"]
    assert request.full_url == "https://api.anthropic.test/v1/messages"
    assert request.get_header("X-api-key") == "secret"
    assert json.loads(request.data)["system"] == "policy"


def test_local_tools_reject_workspace_escape_and_mutating_git(tmp_path):
    tools = LocalTools(config(tmp_path))
    with pytest.raises(APIError, match="escapes"):
        tools.execute("read_file", {"path": "../secret"})
    with pytest.raises(APIError, match="Mutating Git"):
        tools.execute("run_command", {"argv": ["git", "reset", "--hard"]})


def test_read_file_stays_inside_workspace(tmp_path):
    (tmp_path / "hello.txt").write_text("first\nsecond\n")
    tools = LocalTools(config(tmp_path))
    assert (
        tools.execute(
            "read_file",
            {"path": "hello.txt", "start_line": 2, "end_line": 2},
        )
        == "2: second"
    )


def test_agent_executes_tool_then_returns_final_answer(tmp_path):
    class FakeProvider:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, schemas):
            self.calls += 1
            if self.calls == 1:
                return (
                    "",
                    [{"id": "1", "name": "read_file", "arguments": {"path": "a.txt"}}],
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {
                                "id": "1",
                                "type": "function",
                                "function": {
                                    "name": "read_file",
                                    "arguments": '{"path":"a.txt"}',
                                },
                            }
                        ],
                    },
                )
            assert messages[-1]["role"] == "tool"
            assert "hello" in messages[-1]["content"]
            return "finished", [], {"role": "assistant", "content": "finished"}

    (tmp_path / "a.txt").write_text("hello")
    result = run_local_agent(
        "inspect",
        config(tmp_path),
        provider=FakeProvider(),
        tools=LocalTools(config(tmp_path)),
    )
    assert result == "finished"


def test_streaming_agent_does_not_duplicate_text_and_keeps_tool_calls(tmp_path):
    class FakeStreamingProvider:
        def __init__(self):
            self.calls = 0

        def complete_streaming(self, messages, schemas):
            self.calls += 1
            if self.calls == 1:
                yield {"type": "delta", "content": "working"}
                yield {
                    "type": "tool_call",
                    "tool_call": {
                        "id": "1",
                        "name": "read_file",
                        "arguments": {"path": "a.txt"},
                    },
                }
                yield {"type": "final", "content": ""}
                return
            assert messages[-1]["role"] == "tool"
            yield {"type": "delta", "content": "done"}
            yield {"type": "final", "content": "done"}

    (tmp_path / "a.txt").write_text("hello")
    snapshots: list[list[dict]] = []
    result = run_local_agent(
        "inspect",
        config(tmp_path, stream=True),
        provider=FakeStreamingProvider(),
        tools=LocalTools(config(tmp_path)),
        checkpoint=lambda messages: snapshots.append([dict(m) for m in messages]),
    )

    assert result == "done"
    final_messages = snapshots[-1]
    assistant_messages = [
        message for message in final_messages if message["role"] == "assistant"
    ]
    assert [message.get("content") for message in assistant_messages] == ["", "done"]
    assert assistant_messages[0]["tool_calls"][0]["function"]["name"] == "read_file"
    assert "working" not in json.dumps(final_messages)


def test_verifier_requires_structured_verdict():
    verdict = _parse_verification_verdict(
        json.dumps(
            {
                "status": "passed",
                "checks": ["pytest"],
                "failed_checks": [],
                "retry_instruction": None,
            }
        )
    )
    assert verdict.passed

    # Prose with an embedded JSON body is salvaged, not dropped.
    salvaged = _parse_verification_verdict(
        'All checks ran fine. Here is the verdict: {"status": "passed", '
        '"checks": ["pytest"], "failed_checks": [], "retry_instruction": null}'
    )
    assert salvaged.passed

    # Unparseable prose degrades to an honest blocked verdict instead of
    # crashing the run with an APIError.
    blocked = _parse_verification_verdict("tests look fine")
    assert not blocked.passed
    assert blocked.status.value == "blocked"
    assert blocked.retry_instruction is not None


def test_read_artifact_uses_shared_bounded_resolver(tmp_path):
    store = MemoryArtifactStore()
    artifact = store.put("abcdefghij")
    tools = LocalTools(
        config(tmp_path),
        artifact_resolver=ArtifactResolver(store, max_bytes=5),
    )
    result = json.loads(
        tools.execute(
            "read_artifact",
            {"uri": artifact.uri, "offset": 2, "limit": 4},
        )
    )
    assert result["content"] == "cdef"
    assert result["next_offset"] == 6


def test_model_failure_refunds_reserved_tokens(tmp_path):
    class FailingProvider:
        def complete(self, messages, schemas):
            raise APIError("endpoint failed")

    ledger = TokenLedger(
        TokenBudget(
            max_run_input=10000,
            max_run_output=10000,
            max_turn_input=10000,
            max_turn_output=10000,
            max_agent_input=10000,
            max_agent_output=10000,
        )
    )
    with pytest.raises(APIError, match="endpoint failed"):
        from jarvis_cli.local_agent import _run_single_agent

        _run_single_agent(
            "inspect",
            config(tmp_path),
            provider=FailingProvider(),
            tools=LocalTools(config(tmp_path)),
            ledger=ledger,
        )
    assert ledger.totals(include_reserved=True).input_tokens == 0


def test_probe_model_requires_native_tool_call(tmp_path):
    class Provider:
        last_usage = {"input_tokens": 4, "output_tokens": 2}

        def complete(self, messages, tools):
            assert tools[0]["name"] == "jarvis_capability_probe"
            return (
                "",
                [
                    {
                        "name": "jarvis_capability_probe",
                        "arguments": {"value": "ok"},
                    }
                ],
                {},
            )

    result = probe_model(config(tmp_path), Provider())
    assert result["status"] == "ok"
    assert result["native_tool_calling"] is True
    assert result["usage"]["input_tokens"] == 4


def test_probe_model_rejects_prose_only_endpoint(tmp_path):
    class Provider:
        last_usage = {}

        def complete(self, messages, tools):
            return ("I cannot call tools.", [], {})

    with pytest.raises(APIError, match="native tool calling failed"):
        probe_model(config(tmp_path), Provider())


def test_local_provider_does_not_replay_ambiguous_inference_timeout(tmp_path):
    calls = []

    def opener(_request, timeout):
        calls.append(timeout)
        raise TimeoutError("read timed out after server may have accepted request")

    provider = ModelProvider(
        config(tmp_path, base_url="http://inference:8080/v1"),
        opener=opener,
    )
    with pytest.raises((TimeoutError, APIError)):
        provider.complete([{"role": "user", "content": "inspect"}], [])
    assert len(calls) == 1


def test_run_budget_exhaustion_ends_gracefully(tmp_path):
    """Exhausted run output budget must return a summary, not raise."""
    import jarvis_cli.local_agent as la
    from jarvis_core.tokens import TokenBudget, TokenLedger as _TokenLedger

    class FakeProvider:
        last_usage = {"prompt_tokens": 10, "completion_tokens": 7_000}

        def complete(self, messages, tools):
            return (
                "working",
                [
                    {
                        "id": "t1",
                        "name": "apply_patch",
                        "arguments": {"file": "a.txt"},
                    }
                ],
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "t1",
                            "type": "function",
                            "function": {
                                "name": "apply_patch",
                                "arguments": '{"file": "a.txt", "patch": "-x\\n+y"}',
                            },
                        }
                    ],
                },
            )

    cfg = config(tmp_path, max_output_tokens=100)
    # Real ledger: turn 1 commits 7k actual output tokens, turn 2 reservation
    # then exceeds the remaining run-output budget.
    ledger = _TokenLedger(
        TokenBudget(
            max_run_input=32_000,
            max_run_output=8_000,
            max_turn_input=32_000,
            max_turn_output=8_000,
            max_agent_input=32_000,
            max_agent_output=1_000_000,
        )
    )
    result = la._run_single_agent(
        "patch a.txt manually", cfg, provider=FakeProvider(), ledger=ledger
    )

    assert isinstance(result, str)
    assert result.startswith("Run stopped:")
    assert "budget exceeded" in result
    assert "apply_patch" in result
    assert "JARVIS_MAX_OUTPUT_TOKENS" in result


def test_run_command_shell_deny_is_corrective(tmp_path):
    tool = LocalTools(config(tmp_path, accept_commands=True))
    with pytest.raises(APIError) as denied_shell:
        tool.execute("run_command", {"argv": ["sh", "-c", "echo hi > f.txt"]})
    message = str(denied_shell.value)
    assert "apply_patch" in message
    assert "shell" in message.lower()


def test_run_command_disallowed_is_corrective(tmp_path):
    tool = LocalTools(config(tmp_path, accept_commands=True))
    with pytest.raises(APIError) as denied:
        tool.execute("run_command", {"argv": ["echo", "hi", ">", "f.txt"]})
    message = str(denied.value)
    assert "git" in message  # allowlist is named
    assert "apply_patch" in message


def test_verifier_prose_gets_one_corrective_verdict_nudge(tmp_path):
    """Verifier prose is nudged once toward submit_verdict, then salvaged."""
    import jarvis_cli.local_agent as la
    from jarvis_cli.local_agent import _run_single_agent

    class FakeProvider:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, schemas):
            self.calls += 1
            if self.calls == 1:
                return (
                    "tests look fine",
                    [],
                    {"role": "assistant", "content": "tests look fine"},
                )
            nudged = any(
                "submit_verdict" in m.get("content", "")
                for m in messages
                if m["role"] == "user"
            )
            assert nudged, "corrective nudge must precede the retry"
            return (
                json.dumps(
                    {
                        "status": "passed",
                        "checks": ["pytest"],
                        "failed_checks": [],
                        "retry_instruction": None,
                    }
                ),
                [
                    {
                        "id": "v1",
                        "name": "submit_verdict",
                        "arguments": {
                            "status": "passed",
                            "checks": ["pytest"],
                            "failed_checks": [],
                            "retry_instruction": None,
                        },
                    }
                ],
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "v1",
                            "type": "function",
                            "function": {
                                "name": "submit_verdict",
                                "arguments": json.dumps(
                                    {
                                        "status": "passed",
                                        "checks": ["pytest"],
                                        "failed_checks": [],
                                        "retry_instruction": None,
                                    }
                                ),
                            },
                        }
                    ],
                },
            )

    provider = FakeProvider()
    verdict_call = la._run_single_agent(
        "verify the fizz buzz implementation",
        config(tmp_path),
        provider=provider,
        role="verifier",
    )
    assert provider.calls == 2
    parsed = la._parse_verification_verdict(verdict_call)
    assert parsed.passed


def test_apply_patch_normalizes_missing_trailing_newline(tmp_path):
    """git apply rejects patch text without a final newline; normalize locally."""
    from jarvis_cli.local_agent import LocalTools

    tools = LocalTools(config(tmp_path, allow_edits=True, accept_edits=True))
    tools.execute(
        "apply_patch",
        {"patch": '--- /dev/null\n+++ b/hello.py\n@@ -0,0 +1,1 @@\n+print("hi")'},
    )
    assert (tmp_path / "hello.py").read_text() == 'print("hi")\n'


def test_web_search_hidden_when_endpoint_unconfigured(monkeypatch):
    """An unusable tool is not advertised to the model."""
    from jarvis_cli.local_agent import (
        TOOL_SCHEMAS,
        VERDICT_TOOL_SCHEMA,
        _ready_schemas,
        web_search_ready,
    )

    monkeypatch.delenv("JARVIS_SEARCH_URL", raising=False)
    assert not web_search_ready()
    names = [s["name"] for s in _ready_schemas(list(TOOL_SCHEMAS))]
    assert "web_search" not in names
    assert "apply_patch" in names
    verifier_names = [
        s["name"] for s in _ready_schemas([*TOOL_SCHEMAS, VERDICT_TOOL_SCHEMA])
    ]
    assert "submit_verdict" in verifier_names

    monkeypatch.setenv("JARVIS_SEARCH_URL", "http://searx.test")
    assert web_search_ready()
    assert "web_search" in [s["name"] for s in _ready_schemas(list(TOOL_SCHEMAS))]
