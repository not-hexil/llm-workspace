#!/usr/bin/env bash
# Download each model into $LLAMA_CACHE and check it answers one prompt.
# Usage: ./prefetch.sh          -> all models
#        ./prefetch.sh gemma    -> only ids containing "gemma"
set -euo pipefail

export LLAMA_CACHE="$HOME/Projects/llm-workspace/models"
SERVER="$HOME/Projects/llm-workspace/src/llama.cpp/build/bin/llama-server"
PORT=18080
FILTER="${1:-}"

# id | flags  (keep in sync with ~/.config/llama-swap/config.yaml, minus --offline/--host/--port/ctx)
MODELS=(
  "qwen4-35b-a3b|-hf unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe 25 --no-mmproj -fa on -ctk q8_0 -ctv q8_0"
  "gpt-oss-20b|-hf ggml-org/gpt-oss-20b-GGUF -fa on"
  "gemma-4-12b|-hf unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL --spec-type draft-mtp --spec-draft-n-max 4 -fa on"
)

cleanup() { [[ -n "${pid:-}" ]] && kill "$pid" 2>/dev/null || true; }
trap cleanup EXIT

for entry in "${MODELS[@]}"; do
  id="${entry%%|*}"; flags="${entry#*|}"
  [[ -n "$FILTER" && "$id" != *"$FILTER"* ]] && continue

  echo "=== $id: downloading / loading ==="
  # shellcheck disable=SC2086
  "$SERVER" $flags -c 8192 --jinja --host 127.0.0.1 --port "$PORT" > "/tmp/prefetch-$id.log" 2>&1 &
  pid=$!

  until curl -sf "http://127.0.0.1:$PORT/health" > /dev/null; do
    if ! kill -0 "$pid" 2>/dev/null; then
      echo "!!! $id exited early — last log lines:"; tail -n 40 "/tmp/prefetch-$id.log"; exit 1
    fi
    sleep 5
  done

  echo "=== $id: test prompt ==="
  curl -s "http://127.0.0.1:$PORT/v1/chat/completions" \
    -H 'Content-Type: application/json' \
    -d '{"messages":[{"role":"user","content":"Reply with exactly: ok"}],"max_tokens":1024}' \
    | jq -r '"answer: \(.choices[0].message.content)\ngen tok/s: \(.timings.predicted_per_second)"'

  kill "$pid"; wait "$pid" 2>/dev/null || true; pid=""
  echo
done
echo "Cache: $LLAMA_CACHE ($(du -sh "$LLAMA_CACHE" | cut -f1))"
