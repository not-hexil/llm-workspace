#!/bin/bash
# miniround.sh <ctx> <first n-cpu-moe to try>: llama.cpp, VoltaXceed original, VoltaXceed tuned; one attempt per task, serial.
S=$(dirname "$0"); R=$HOME/Projects/VoltaXceed/build-sm120/run; K=$(($1/1024))k; export CTX=$1
A="coder-mini --harness direct --models qwen4-35b-a3b --deadline 900 --repeats 1 --name"; M="reserve_extra_mb=1200;grow=512"
U=$(nvidia-smi --query-gpu=memory.used --format=csv,noheader,nounits); [ "$U" -lt 1500 ] || { echo "ABORT: GPU in use ($U MiB)"; exit 1; }
echo "##### llama $K $(date +%T)"; bash $S/minillama.sh $1 $2 "$A mini-llama-$K"; sleep 4
echo "##### vx-orig $K $(date +%T)"; VX_S3="$M" bash $R/gate.sh "$A mini-vxorig-$K"; cp $R/gate-serve.log $R/mini-vxorig-$K.log; sleep 4
echo "##### vx-tuned $K $(date +%T)"; VX_S3="$M;tail_skip=-1;tail_depth=-1" bash $R/gate.sh "$A mini-vxtuned-$K"; cp $R/gate-serve.log $R/mini-vxtuned-$K.log
echo "##### end $(date +%T)"
