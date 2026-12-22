#!/usr/bin/env bash
# Analyst suite (2026-12-18): waits for the two model downloads, then up, fit, run (12 tasks x 2 repeats x 4 models).
set -uo pipefail
cd "$(dirname "$0")/.."
while pgrep -f "bench.py pull" >/dev/null; do sleep 60; done
for m in qwen3.8-27b-q3 ternary-bonsai-2.5-27b; do
  uv run bench.py list analyst | grep -E "^$m " | grep -q cached || { echo "== $m not cached, stopping"; exit 1; }
done
echo "== $(date +%T) up + fit analyst"
uv run bench.py up analyst && uv run bench.py fit analyst || { echo "== fit failed"; exit 1; }
echo "== $(date +%T) run analyst"
uv run bench.py run analyst --name analyst-all
echo "== $(date +%T) analyst done exit=$?"
