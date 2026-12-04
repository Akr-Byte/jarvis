"""Semantic mutation planning, impact analysis, and regression completion gates."""

from __future__ import annotations

from jarvis_cli import config as jarvis_config

from contextvars import ContextVar
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Any

from .efficiency_runtime import _category, compile_task_context
from .impact_v07 import change_impact

_INSTALLED = False
_PLAN: ContextVar["PatchPlan | None"] = ContextVar("jarvis_patch_plan", default=None)
_DISCOVERED: ContextVar[set[str] | None] = ContextVar(
    "jarvis_discovered_paths", default=None
)


@dataclass(frozen=True)
class PatchTarget:
    path: str
    symbols: tuple[str, ...] = ()
    tests: tuple[str, ...] = ()
    impact: tuple[str, ...] = ()


@dataclass(frozen=True)
class PatchPlan:
    goal: str
    category: str
    targets: tuple[PatchTarget, ...]
    allow_new_files: bool
    config_impact: tuple[str, ...] = ()
    deployment_impact: tuple[str, ...] = ()

    @property
    def paths(self) -> set[str]:
        return {target.path for target in self.targets}

    def to_dict(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "category": self.category,
            "allow_new_files": self.allow_new_files,
            "config_impact": list(self.config_impact),
            "deployment_impact": list(self.deployment_impact),
            "targets": [
                {
                    "path": target.path,
                    "symbols": list(target.symbols),
                    "tests": list(target.tests),
                    "impact": list(target.impact),
                }
                for target in self.targets
            ],
        }


def _git(workspace: Path, *args: str) -> str:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=workspace,
            text=True,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def build_patch_plan(task: str, workspace: Path) -> PatchPlan:
    try:
        payload = json.loads(compile_task_context(task, workspace))
    except (ValueError, TypeError):
        payload = {}
    raw_targets = []
    seen: set[str] = set()
    for item in payload.get("relevant_structure", [])[:20]:
        path = str(item.get("path") or "")
        if not path or path in seen:
            continue
        seen.add(path)
        raw_targets.append(item)
    try:
        blast = change_impact(
            workspace, [str(item.get("path")) for item in raw_targets]
        )
    except Exception:
        blast = {"importers": [], "tests": [], "config": [], "deployment": []}

    targets = []
    global_importers = tuple(str(value) for value in blast.get("importers", [])[:40])
    global_tests = tuple(str(value) for value in blast.get("tests", [])[:40])
    for item in raw_targets:
        tests = tuple(
            dict.fromkeys(
                [str(value) for value in item.get("tests", [])[:16]]
                + list(global_tests)
            )
        )[:40]
        targets.append(
            PatchTarget(
                path=str(item.get("path")),
                symbols=tuple(str(value) for value in item.get("symbols", [])[:30]),
                tests=tests,
                impact=global_importers,
            )
        )
    allow_new = bool(re.search(r"\b(add|create|implement|introduce|new)\b", task, re.I))
    return PatchPlan(
        task[:600],
        _category(task),
        tuple(targets),
        allow_new,
        tuple(str(value) for value in blast.get("config", [])[:40]),
        tuple(str(value) for value in blast.get("deployment", [])[:40]),
    )


def _patch_paths(patch: str) -> set[str]:
    paths: set[str] = set()
    for line in patch.splitlines():
        if not line.startswith("+++ "):
            continue
        value = line[4:].strip().split("\t", 1)[0]
        if value == "/dev/null":
            continue
        if value.startswith("b/"):
            value = value[2:]
        paths.add(value)
    return paths


def _argument_path(arguments: dict[str, Any]) -> str | None:
    for key in ("path", "file", "filename"):
        value = arguments.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip().replace("\\", "/")
    return None


# Paths that may never be created or modified by a plan, regardless of the
# task: repository metadata, environment/secrets, and Jarvis' own trust and
# hook configuration. Reused by the new-file policy below (P07).
_PROTECTED_NEW_FILE_PREFIXES = (
    ".git/",
    ".jarvis/",
    ".env",
)


def _is_protected_new_path(normalized: str) -> bool:
    lowered = normalized.casefold()
    if lowered == ".env" or lowered.startswith(".env."):
        return True
    return any(
        lowered == prefix.rstrip("/") or lowered.startswith(prefix)
        for prefix in _PROTECTED_NEW_FILE_PREFIXES
    )


def _allowed(
    path: str,
    plan: PatchPlan,
    discovered: set[str],
    workspace: Path,
) -> bool:
    # Only strip a literal leading "./" — lstrip("./") previously collapsed
    # "../etc-placeholder" into "etc-placeholder", laundering an out-of-scope
    # traversal into an allowed relative path (CLI-5).
    normalized = path
    while normalized.startswith("./"):
        normalized = normalized[2:]
    parts = Path(normalized).parts
    if normalized.startswith("/") or ".." in parts:
        # Absolute paths and parent traversal never leave the guard here.
        return False
    if normalized in plan.paths or normalized in discovered:
        return True
    candidate = workspace / normalized
    if candidate.exists():
        return False
    if not plan.allow_new_files:
        return False
    if _is_protected_new_path(normalized):
        return False
    # A creation request may legitimately add any new file inside the
    # workspace (Makefile, README, config at the root, ...); the old
    # parent-of-plan / src|tests|docs allowlist rejected those (P07).
    return True


def _extract_evidence_footer(result: str) -> dict[str, Any]:
    marker = "Efficiency/evidence: "
    index = result.rfind(marker)
    if index < 0:
        return {}
    try:
        return json.loads(result[index + len(marker) :].splitlines()[0])
    except (ValueError, TypeError):
        return {}


def install_patch_guard() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    from . import local_agent

    base_tools = local_agent.LocalTools
    base_run = local_agent.run_local_agent

    class PlanAwareTools(base_tools):
        def execute(self, name: str, arguments: dict[str, Any]) -> str:
            plan = _PLAN.get()
            discovered = _DISCOVERED.get()
            if discovered is None:
                discovered = set()
            if name in {"read_file", "inspect_files"}:
                path = _argument_path(arguments)
                if path:
                    discovered.add(path.lstrip("./"))
            if plan is not None and name in {
                "apply_patch",
                "write_file",
                "edit_file",
            }:
                paths = (
                    _patch_paths(
                        str(arguments.get("patch") or arguments.get("diff") or "")
                    )
                    if name == "apply_patch"
                    else {_argument_path(arguments) or ""}
                )
                paths.discard("")
                rejected = sorted(
                    path
                    for path in paths
                    if not _allowed(path, plan, discovered, Path(self.root))
                )
                if rejected:
                    raise PermissionError(
                        "semantic patch plan rejected out-of-scope mutation: "
                        + ", ".join(rejected)
                        + "; inspect the file first or revise the plan"
                    )
            return super().execute(name, arguments)

    def guarded_run(task: str, config, **kwargs):
        workspace = Path(config.workspace).resolve()
        plan = build_patch_plan(task, workspace) if config.allow_edits else None
        discovered: set[str] = set()
        plan_token = _PLAN.set(plan)
        discovered_token = _DISCOVERED.set(discovered)
        before = set(_git(workspace, "diff", "--name-only").splitlines())
        try:
            plan_pill = jarvis_config.getenv(
                "JARVIS_MUTATION_PLAN_PILL", "true"
            ).casefold() in {
                "1",
                "true",
                "yes",
            }
            if plan is not None and plan_pill:
                task = (
                    task
                    + "\n\n[Structured mutation plan]\n"
                    + json.dumps(
                        plan.to_dict(),
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\nDo not edit outside this plan unless you first inspect the exact path and the evidence justifies expanding scope. Use listed tests/config/deployment impact to choose targeted verification."
                )
            result = base_run(task, config, **kwargs)
            after = set(_git(workspace, "diff", "--name-only").splitlines())
            new_changed = after - before
            if plan is not None:
                unexpected = sorted(
                    path
                    for path in new_changed
                    if not _allowed(path, plan, discovered, workspace)
                )
                if unexpected:
                    result += (
                        "\n\nCompletion gate: INCOMPLETE — mutation escaped the structured patch plan: "
                        + ", ".join(unexpected)
                    )
            evidence = _extract_evidence_footer(result)
            if (
                plan is not None
                and plan.category == "bugfix"
                and new_changed
                and int(evidence.get("tests_passed", 0) or 0) == 0
            ):
                result += "\n\nCompletion gate: INCOMPLETE — a nontrivial bug fix changed files but no successful regression/verification test was recorded."
            return result
        finally:
            _PLAN.reset(plan_token)
            _DISCOVERED.reset(discovered_token)

    local_agent.LocalTools = PlanAwareTools
    local_agent.run_local_agent = guarded_run
    _INSTALLED = True
