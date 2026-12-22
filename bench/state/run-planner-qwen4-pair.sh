#!/usr/bin/env bash
# Planner category for the two Qwen4 builds only: incumbent UD-Q4_K_XL vs GSQ-RCO Q4_K_S + n-gram.
set -uo pipefail
cd "$(dirname "$0")/.."
M=qwen4-35b-a3b,qwen4-35b-a3b-gsq
echo "== $(date +%T) up";    uv run bench.py up planner
echo "== $(date +%T) fit";   uv run bench.py fit planner --only $M
# speed skipped (run later)                                         
echo "== $(date +%T) run";   uv run bench.py run planner --models $M --name planner-qwen4-pair
echo "== $(date +%T) done exit=$?"
