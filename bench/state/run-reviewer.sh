#!/usr/bin/env bash
# Reviewer suite (2026-12-19): waits for the downloads, then up, fit, run (15 tasks x 2 repeats x 6 models).
set -uo pipefail
cd "$(dirname "$0")/.."
while pgrep -f "bench.py pull" >/dev/null; do sleep 30; done
for m in gemma-4-26b-a4b-gpu muse-glimmer-30b; do
  uv run bench.py list reviewer | grep -E "^$m " | grep -q cached || { echo "== $m not cached, stopping"; exit 1; }
done
echo "== $(date +%T) up + fit reviewer"
uv run bench.py up reviewer && uv run bench.py fit reviewer || { echo "== fit failed"; exit 1; }
echo "== $(date +%T) fit done"
cat state/fit.json | python3 -I -c "import json,sys;[print(k,v) for k,v in json.load(sys.stdin).items() if k.startswith('reviewer:')]"
echo "== $(date +%T) run reviewer"
uv run bench.py run reviewer --name reviewer-all
echo "== $(date +%T) reviewer done exit=$?"
