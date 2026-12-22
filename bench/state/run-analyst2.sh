#!/usr/bin/env bash
# qwen3.8-27b-q3 removed from analyst (2026-12-18, too slow). Waits for qwen4 to finish its 24 answers in
# analyst-all, stops that run before qwen3.8 starts, then runs the last two models.
set -uo pipefail
cd "$(dirname "$0")/.."
d=$(ls -td results/*-analyst-all | head -1)
while n=$(grep -c '"model": "qwen4-35b-a3b"' "$d/raw.jsonl" 2>/dev/null); [ "${n:-0}" -lt 24 ]; do
  kill -0 217500 2>/dev/null || { echo "== first run ended early"; break; }
  sleep 20
done
kill 216661 217497 217500 2>/dev/null
sleep 5
echo "== $(date +%T) qwen4 done in $d; run swift + bonsai"
uv run bench.py run analyst --models swift-qwen4-35b-a3b,ternary-bonsai-2.5-27b --name analyst-rest
echo "== $(date +%T) analyst done exit=$?"
