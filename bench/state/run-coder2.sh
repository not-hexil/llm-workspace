#!/usr/bin/env bash
# Resume after the proxy-cleanup crash: inkling-2-mini is done in results/*-coder-rest; this runs the last 3 models.
set -uo pipefail
cd "$(dirname "$0")/.."
echo "== $(date +%T) remaining 3"
uv run bench.py run coder --models inkling-2-mini-gsq,ornith-1.5-35b-a3b,swift-qwen4-35b-a3b --repeats 1 --name coder-rest2
echo "== $(date +%T) coder done exit=$?"
