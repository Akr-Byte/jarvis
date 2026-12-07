from jarvis_cli.attachments import attachment_context, expand_attachment_paths
from jarvis_cli.mcp import load_mcp_config
from jarvis_cli.sessions import SessionStore


def test_session_continuation_fork_archive_and_approval(tmp_path):
    store = SessionStore(tmp_path / "sessions.db")
    session = store.create(
        workspace=str(tmp_path), task="hello", model="coder", name="one"
    )
    store.append_message(session.id, "assistant", "hi")
    approval = store.request_approval(session.id, "patch", {"path": "a.py"})
    resumed, transcript, pending = store.resume(session.id)
    assert resumed.status == "awaiting_approval"
    assert [item["content"] for item in transcript] == ["hello", "hi"]
    assert pending[0]["id"] == approval
    store.resolve_approval(approval, True)
    child = store.fork(session.id, name="branch")
    assert child.parent_id == session.id
    assert len(store.transcript(child.id)) == 2
    assert store.rename(child.id, "renamed").name == "renamed"
    store.archive(child.id)
    assert child.id not in {item.id for item in store.list()}
    assert child.id in {item.id for item in store.list(include_archived=True)}


def test_multimodal_selection_preview_and_budget(tmp_path):
    (tmp_path / "a.txt").write_text("hello")
    nested = tmp_path / "src"
    nested.mkdir()
    (nested / "b.py").write_text("print('ok')")
    selected = expand_attachment_paths(tmp_path, ["**/*.py", "a.txt"])
    assert {item.name for item in selected} == {"a.txt", "b.py"}
    context, descriptors = attachment_context(tmp_path, ["a.txt"])
    assert "BEGIN ATTACHMENT" in context
    assert descriptors[0].estimated_tokens > 0


def test_mcp_policy_config(tmp_path):
    config = tmp_path / "mcp.toml"
    config.write_text("""
[servers.docs]
transport = "http"
endpoint = "https://mcp.example.com"
health_interval_seconds = 10

[servers.docs.tools.search]
allow = true
requires_approval = false
read_only = true
""")
    loaded = load_mcp_config(config)
    assert loaded["docs"].permissions[0].allow
    assert loaded["docs"].permissions[0].read_only
