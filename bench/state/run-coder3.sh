#!/usr/bin/env bash
# Qwen4 UD added to coder (2026-12-18). Waits for run-coder2.sh (pid 172548) so llama-swap is not reloaded mid-task.
set -uo pipefail
cd "$(dirname "$0")/.."
while kill -0 172548 2>/dev/null; do sleep 60; done
echo "== $(date +%T) up + fit qwen4 UD"
uv run bench.py up coder && uv run bench.py fit coder --only qwen4-35b-a3b
echo "== $(date +%T) run qwen4 UD"
uv run bench.py run coder --models qwen4-35b-a3b --repeats 1 --name coder-ud
echo "== $(date +%T) coder done exit=$?"
