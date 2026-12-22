#!/usr/bin/env bash
# Coder at repeat 1 (devstral dropped). Flint already has tasks r01-r05 in results/20261218-0827-coder-all;
# here it does the rest, then the other 4 models do every task. Merged afterwards into results/20261218-coder-all.
set -uo pipefail
cd "$(dirname "$0")/.."
echo "== $(date +%T) flint rest"
uv run bench.py run coder --models flint-v1.1 --only co-r06-futex-mutex,co-r07-vma,co-r08-gpt,co-r09-kernel-int3,co-c01-ebr,co-c02-intrusive-list,co-c03-fixed-pool,co-c04-mpmc,co-c05-mmap-file,co-c06-timer-wheel,co-k01-buddy,co-k02-ticket-lock,co-k03-ksnprintf --repeats 1 --name coder-flint-rest
echo "== $(date +%T) others"
uv run bench.py run coder --models inkling-2-mini,inkling-2-mini-gsq,ornith-1.5-35b-a3b,swift-qwen4-35b-a3b --repeats 1 --name coder-rest
echo "== $(date +%T) coder done exit=$?"
