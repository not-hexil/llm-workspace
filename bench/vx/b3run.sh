#!/bin/bash
# b3run.sh <tag> [serve flags]; extra env comes from the caller
G=$(find -L ~/Projects/llm-workspace/models/models--unsloth--Qwen4* -name "Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf" | head -1)
D=$(dirname "$0"); T=$1; shift
VXSB_CMD="/bin/bash $HOME/Projects/VoltaXceed/build-sm120/run/b3.sh" timeout 1500 bash $D/vxsb.sh "$G" "$T" "$@"
