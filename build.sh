#!/usr/bin/env bash
# Build jarvis-agent-cli wheel (published PyPI package; individually consumable).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$ROOT"
python3 -m pip wheel . --no-deps -w dist
echo "wheel built in dist/"
