#!/bin/bash
# cutoff.sh: rerun, at 128K context and a 32,768-token answer limit, the coder-mini tasks that hit the 16,384 limit on each engine.
S=$(dirname "$0"); R=$HOME/Projects/VoltaXceed/build-sm120/run; export CTX=131072; M="reserve_extra_mb=1200;grow=512"
A="coder-mini --harness direct --models qwen4-35b-a3b --deadline 900 --repeats 1"
only() { python3 -I - "$1" <<'P'
import glob,json,sys
d=sorted(glob.glob(f"/home/helbound/Projects/llm-workspace/bench/results/*-mini-{sys.argv[1]}-128k/raw.jsonl"))[-1]
print(",".join(r["task_id"] for r in map(json.loads,open(d)) if r.get("finish")=="length"))
P
}
U=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits); [ "$U" -lt 1500 ] || { echo "ABORT: GPU in use ($U MiB)"; exit 1; }
echo "##### vx-tuned $(date +%T) $(only vxtuned)"; VX_S3="$M;tail_skip=-1;tail_depth=-1" bash $R/gate.sh "$A --only $(only vxtuned) --name cut32-vxtuned-128k"; cp $R/gate-serve.log $R/cut32-vxtuned.log; sleep 4
echo "##### vx-orig $(date +%T) $(only vxorig)"; VX_S3="$M" bash $R/gate.sh "$A --only $(only vxorig) --name cut32-vxorig-128k"; cp $R/gate-serve.log $R/cut32-vxorig.log; sleep 4
echo "##### llama $(date +%T) $(only llama)"; bash $S/minillama.sh 131072 25 "$A --only $(only llama) --name cut32-llama-128k"
echo "##### end $(date +%T)"
