#!/bin/bash
# minillama.sh <ctx> <n-cpu-moe> "<bench.py run args>": live llama.cpp planner flags on port 8091, then one bench run.
CTX=$1; MOE=$2; cd ~/Projects/llm-workspace/bench; LOG=$(dirname "$0")/minillama-$CTX.log
start() {
	LLAMA_CACHE=$HOME/Projects/llm-workspace/models ../src/llama.cpp/build/bin/llama-server --host 127.0.0.1 --port 8091 --offline --jinja -fa on --threads 8 \
		-hf unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --no-mmproj -c $CTX -np 1 \
		-ctk q8_0 -ctv q8_0 --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0 --n-cpu-moe $1 > "$LOG" 2>&1 & SP=$!
	until curl -sf http://127.0.0.1:8091/health >/dev/null; do kill -0 $SP 2>/dev/null || return 1; sleep 1; done
	F=$(nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits); echo "llama.cpp ctx $CTX n-cpu-moe $1: free VRAM $F MiB"; [ "$F" -ge 500 ]
}
trap 'kill $SP 2>/dev/null' EXIT
until start $MOE; do kill $SP 2>/dev/null; wait $SP 2>/dev/null; MOE=$((MOE+1)); [ $MOE -gt 27 ] && { echo "ABORT: no fitting n-cpu-moe"; tail -5 "$LOG"; exit 1; }; done
LLAMA_SWAP_URL=http://127.0.0.1:8091 LLAMA_SWAP_API_KEY=none uv run bench.py run $3
