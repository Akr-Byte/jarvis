# AI Agent Repository Instructions

## Branch and MR workflow for AI agents

Before starting any new audit, feature, or bug-fix task, check that all open merge requests/pull requests in this repository are merged or explicitly blocked by the user. If none are open, create a fresh branch from the repository's default branch (`main`, or `master` for Forge) with a descriptive name matching the work, such as `audit/feature-gap-review`, `fix/release-ruff`, or `docs/ai-agent-branch-workflow`.

Never push follow-up work to an already-merged feature branch; that hides changes from review and MR visibility. For cross-repository work, use the same descriptive branch name in each affected repository where possible, open a separate MR/PR for every repository, and include the audit scope plus verification evidence in each description.

## Release and dependency rule
- Consume `jarvis-agent-core` from a published PyPI release in merge-ready changes. Update exact pins in `pyproject.toml`, docs, CI assertions, and tests together.
- Jarvis is a local CLI/agent consumer; do not couple it to AI Stack internals.

## Local pre-commit/pre-push gate (required)
Before any commit or push, run local checks and do not push if they fail:
- `python -m ruff format --check src tests`
- `python -m ruff check src tests --select E9,F63,F7,F82`
- `python -m pytest -q` (or targeted tests plus affected CI suites)
- Any repo scripts/checks used by CI for touched files

Do not commit/push with failing format/lint/tests. CI must be expected green before push.
