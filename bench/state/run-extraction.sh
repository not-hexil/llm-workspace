#!/usr/bin/env bash
# Extraction suite (2026-12-22): waits for the fast split/merge, then down fast, up, fit, run.
set -uo pipefail
cd "$(dirname "$0")/.."
until grep -q "fast split done" state/run-fast-split.log; do sleep 30; done
uv run bench.py down fast
echo "== $(date +%T) up + fit extraction"
uv run bench.py up extraction && uv run bench.py fit extraction || { echo "== fit failed"; exit 1; }
python3 -I -c "import json;[print(k,v) for k,v in json.load(open('state/fit.json')).items() if k.startswith('extraction:')]"
echo "== $(date +%T) run extraction"
uv run bench.py run extraction --name extraction-all
echo "== $(date +%T) extraction done exit=$?"
