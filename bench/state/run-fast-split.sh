#!/usr/bin/env bash
# 2026-12-22: nanbeige dropped from fast mid-run. Stop the run when it reaches nanbeige, run bonsai alone,
# then merge both into one run folder (<first run>-merged) and pack it.
set -uo pipefail
cd "$(dirname "$0")/.."
LOG=state/run-fast.log
until grep -q "nanbeige4.3-3b fa-" "$LOG" || grep -q "fast done" "$LOG"; do sleep 20; done
FIRST=$(ls -d results/*-fast-all | tail -1)
if grep -q "nanbeige4.3-3b fa-" "$LOG"; then
  echo "== $(date +%T) stopping first run at nanbeige ($FIRST)"
  pkill -f "bench.py run fast --name fast-all"; sleep 10
fi
echo "== $(date +%T) bonsai"
uv run bench.py run fast --models ternary-bonsai-2.5-27b --name fast-bonsai
SECOND=$(ls -d results/*-fast-bonsai | tail -1)
echo "== $(date +%T) merge $FIRST + $SECOND"
uv run python -I - "$FIRST" "$SECOND" <<'PY'
import json, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path.cwd()))
import bench
a, b = Path(sys.argv[1]), Path(sys.argv[2])
out = Path(str(a) + "-merged"); out.mkdir()
recs = [l for d in (a, b) for l in (d / "raw.jsonl").read_text().splitlines()
        if json.loads(l)["model"] != "nanbeige4.3-3b"]
(out / "raw.jsonl").write_text("\n".join(recs) + "\n")
for d in (a, b):
    for sub in ("calls", "ui"):
        if (d / sub).exists():
            shutil.copytree(d / sub, out / sub, dirs_exist_ok=True)
shutil.rmtree(out / "calls" / "nanbeige4.3-3b", ignore_errors=True)
meta = json.loads((b / "meta.json").read_text())
meta["models"] = list(dict.fromkeys(json.loads(r)["model"] for r in recs))
(out / "meta.json").write_text(json.dumps(meta, indent=2))
bench.pack(out)
print("merged ->", out, len(recs), "records")
PY
echo "== $(date +%T) fast split done"
