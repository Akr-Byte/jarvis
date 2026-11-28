# AI Agent Repository Instructions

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
