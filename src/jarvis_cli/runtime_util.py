"""Shared helpers for the v07 runtime layers.

Consolidates utilities that were copy-pasted (with small divergences)
across efficiency_runtime, patch_guard_v07, escalation_v07,
routing_v07, and speculation_v07. Each helper preserves the exact
behavior of the copies it replaces; callers keep their historical
local names as aliases.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def git_output(workspace: Path, *args: str, timeout: float = 5.0) -> str:
    """Run git in ``workspace``; return stripped stdout, or "" on any failure."""
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=workspace,
            text=True,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


_EVIDENCE_FOOTER_MARKER = "Efficiency/evidence: "


def parse_evidence_footer(result: str) -> dict[str, Any]:
    """Parse the trailing ``Efficiency/evidence: {...}`` JSON footer, if any."""
    index = result.rfind(_EVIDENCE_FOOTER_MARKER)
    if index < 0:
        return {}
    try:
        return json.loads(
            result[index + len(_EVIDENCE_FOOTER_MARKER) :].splitlines()[0]
        )
    except (ValueError, TypeError):
        return {}


def is_local_endpoint(base_url: str, provider: str) -> bool:
    """True when the endpoint is a loopback/local provider configuration."""
    try:
        host = (urlparse(base_url).hostname or "").casefold()
    except Exception:
        host = ""
    return host in {
        "localhost",
        "127.0.0.1",
        "::1",
        "jarvis-inference",
    } or provider.casefold() in {"jarvis-inference", "local"}


def candidate_score(text: str) -> float:
    """Score a speculative candidate summary (higher is better)."""
    lowered = text.casefold()
    score = min(0.35, len(text) / 16000)
    score += 0.12 * sum(
        token in lowered for token in ("file", "symbol", "test", "evidence")
    )
    score += 0.15 if "line" in lowered or "sha256" in lowered else 0.0
    score -= 0.35 if "error:" in lowered or "unable" in lowered else 0.0
    return score


__all__ = [
    "candidate_score",
    "difficulty_score",
    "task_category",
    "git_output",
    "is_local_endpoint",
    "parse_evidence_footer",
]


def task_category(task: str) -> str:
    """Classify a task string into a calibration category."""
    text = task.casefold()
    if any(word in text for word in ("bug", "fix", "error", "regression", "broken")):
        return "bugfix"
    if any(
        word in text for word in ("security", "vulnerability", "auth", "permission")
    ):
        return "security"
    if any(word in text for word in ("refactor", "cleanup", "simplify")):
        return "refactor"
    if any(word in text for word in ("test", "coverage", "fixture")):
        return "tests"
    if any(
        word in text for word in ("architecture", "design", "migration", "distributed")
    ):
        return "architecture"
    if any(word in text for word in ("browser", "frontend", "playwright", "ui")):
        return "frontend"
    return "code"


def difficulty_score(task: str) -> float:
    """Heuristic task difficulty in [0, 1] (length + complexity markers)."""
    text = task.casefold()
    score = min(0.45, len(task) / 3000)
    score += 0.12 * sum(
        word in text
        for word in (
            "architecture",
            "migration",
            "security",
            "production",
            "distributed",
            "intermittent",
            "unknown",
            "multiple",
        )
    )
    return min(1.0, score)
