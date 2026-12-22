#!/usr/bin/env bash
# After the Qwen4 pair: the other 4 planner challengers (FDM downloads), then the 256K MTP speed test.
# Runs strictly after the pair, because `up` rewrites the planner block llama-swap is serving from.
set -uo pipefail
cd "$(dirname "$0")/.."
M=swift-qwen4-35b-a3b,inkling-2-mini,gemma-4-26b-a4b,ornith-1.5-35b-a3b
while pgrep -f run-planner-qwen4-pair.sh >/dev/null; do sleep 60; done
echo "== $(date +%T) up";  uv run bench.py up planner
echo "== $(date +%T) fit"; uv run bench.py fit planner --only $M
echo "== $(date +%T) run"; uv run bench.py run planner --models $M --name planner-rest
echo "== $(date +%T) planner-rest done exit=$?"
