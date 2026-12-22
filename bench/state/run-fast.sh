#!/usr/bin/env bash
# Fast / docs / vision suite (2026-12-22): up, fit, run (15 tasks x 5 models).
set -uo pipefail
cd "$(dirname "$0")/.."
echo "== $(date +%T) up + fit fast"
uv run bench.py up fast && uv run bench.py fit fast || { echo "== fit failed"; exit 1; }
echo "== $(date +%T) fit done"
cat state/fit.json | python3 -I -c "import json,sys;[print(k,v) for k,v in json.load(sys.stdin).items() if k.startswith('fast:')]"
echo "== $(date +%T) run fast"
uv run bench.py run fast --name fast-all
echo "== $(date +%T) fast done exit=$?"
