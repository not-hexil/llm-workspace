#!/usr/bin/env bash
# Speed at 256K context: MTP off (base256) vs on (mtp256) for the Qwen4 family.
# Waits for the planner run to finish first (bench ids collide across categories, one block at a time).
set -uo pipefail
cd "$(dirname "$0")/.."
sleep 120   # let run-planner-rest.sh start first
while pgrep -f "run-planner-(qwen4-pair|rest).sh" >/dev/null; do sleep 60; done
echo "== $(date +%T) planner run finished; starting 256K speed"
uv run bench.py down planner
# MTP only for GGUFs that ship the nextn head
MTP=$(uv run python - <<'PY'
import sys; sys.path.insert(0, "../src/llama.cpp/gguf-py")
import bench
from gguf import GGUFReader
ok = []
for m in bench.CATS["mtp256"]["models"]:
    files = bench.cached_files(m)
    if files and any("nextn" in t.name for f in files for t in GGUFReader(str(f)).tensors):
        ok.append(m)
    else:
        print(f"{m}: not downloaded or no MTP head, skipped", file=sys.stderr)
print(",".join(ok))
PY
)
echo "MTP-capable: $MTP"
for cat in base256 mtp256; do
  echo "== $(date +%T) $cat up";    uv run bench.py up $cat
  echo "== $(date +%T) $cat fit";   uv run bench.py fit $cat --only "$MTP"
  echo "== $(date +%T) $cat speed"; uv run bench.py speed $cat --only "$MTP"
  uv run bench.py down $cat
done
echo "== $(date +%T) done"
