"""Tests for the execution-mode diagnostics command."""

from __future__ import annotations

import json

import pytest

from jarvis_cli import main as cli_main
from jarvis_cli.protocol import PROTOCOL_VERSION


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in (
        "INFERENCE_BASE_URL",
        "INFERENCE_API_KEY",
        "AI_STACK_BASE_URL",
        "JARVIS_URL",
        "JARVIS_API_KEY",
        "AGENT_API_KEY",
        "CLOUDFLARE_ACCESS_CLIENT_ID",
        "CLOUDFLARE_ACCESS_CLIENT_SECRET",
    ):
        monkeypatch.delenv(name, raising=False)


def test_doctor_reports_unconfigured_mode(capsys):
    assert cli_main.main(["config-doctor", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == "unconfigured"
    assert report["protocol"]["agent_version"] == PROTOCOL_VERSION
    assert report["local"]["ready"] is False
    assert report["remote"]["ready"] is False


def test_doctor_reports_local_and_remote_without_secrets(monkeypatch, capsys):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference.local/v1")
    monkeypatch.setenv("INFERENCE_API_KEY", "local-secret-value")
    monkeypatch.setenv("AI_STACK_BASE_URL", "http://stack.local")
    monkeypatch.setenv("JARVIS_API_KEY", "remote-secret-value")

    assert cli_main.main(["config-doctor", "--json"]) == 0
    output = capsys.readouterr().out
    report = json.loads(output)
    assert report["mode"] == "local+remote"
    assert report["local"]["ready"] is True
    assert report["remote"]["ready"] is True
    assert "local-secret-value" not in output
    assert "remote-secret-value" not in output


def test_doctor_text_output_is_human_readable(monkeypatch, capsys):
    monkeypatch.setenv("INFERENCE_BASE_URL", "http://inference.local/v1")
    monkeypatch.setenv("INFERENCE_API_KEY", "local-secret-value")
    assert cli_main.main(["config-doctor"]) == 0
    output = capsys.readouterr().out
    assert "mode: local" in output
    assert "Local: ready" in output
    assert "local-secret-value" not in output
