#!/usr/bin/env bash
# ui suite (2026-12-19): up, fit, run (2 briefs x 3 repeats x 6 models). Starts after the reviewer run was judged.
set -uo pipefail
cd "$(dirname "$0")/.."
echo "== $(date +%T) up + fit ui"
uv run bench.py up ui && uv run bench.py fit ui || { echo "== fit failed"; exit 1; }
echo "== $(date +%T) fit done"
cat state/fit.json | python3 -I -c "import json,sys;[print(k,v) for k,v in json.load(sys.stdin).items() if k.startswith('ui:')]"
echo "== $(date +%T) run ui"
uv run bench.py run ui --name ui-all
echo "== $(date +%T) ui done exit=$?"
