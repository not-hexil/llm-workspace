#!/bin/bash
# Host side: gate.sh "<bench.py run args>" ["<more run args>"...]. Real llama-swap key is never sent to VoltaXceed.
R=$HOME/Projects/VoltaXceed/build-sm120/run; cd ~/Projects/llm-workspace/bench
G=$(find -L ~/Projects/llm-workspace/models/models--unsloth--Qwen4* -name "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" | head -1)
rm -f $R/ready $R/stop
VXSB_CMD="/bin/bash $R/gateserve.sh" bash $R/vxsb.sh "$G" & SB=$!
until [ -e $R/ready ]; do kill -0 $SB 2>/dev/null || { echo "server failed"; exit 1; }; sleep 1; done
socat TCP-LISTEN:8093,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:$R/vx.sock & SO=$!
for a in "$@"; do LLAMA_SWAP_URL=http://127.0.0.1:8093 LLAMA_SWAP_API_KEY=none uv run bench.py run $a; done
touch $R/stop; wait $SB; kill $SO
