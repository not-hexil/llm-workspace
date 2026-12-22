# Local LLM stack: llama-swap + Claude Code orchestration

As of 2026-12-22 · Lineup B (phase 1 winners) · Target: CachyOS + Hyprland, Ryzen 7 9700X (8C/16T), 48 GB DDR5, RTX 5070 Ti 16 GB (Blackwell, `sm_120`)

Six local models sit behind one llama-swap endpoint at `127.0.0.1:8080`, one loaded at a time. Claude Code reaches them through a small MCP bridge you run locally. Claude stays the orchestrator: it plans, sends sub-tasks to the local model that fits the role, and checks what comes back.

Phases 1–4 (benchmarking, agentic workflow, RAG, shared graph memory) are in `local-llm-phases.md`. This file gets the base stack running.

---

## 0. Overview

| Role | llama-swap id | Aliases | Quant | Placement | Context |
| --- | --- | --- | --- | --- | --- |
| Planner / architect / analyst | `qwen4-35b-a3b` | `planner`, `architect`, `analyst` | Unsloth UD-Q4_K_XL (36.2 GB download, ~24.7 GB resident) | MoE experts split GPU/RAM, n-gram table read from SSD | 128K |
| Reviewer, ui | `inkling-2-mini` | `reviewer`, `review`, `ui` | Unsloth UD-Q3_K_XL (13.6 GB) | 100% GPU (14.4 GB at 64K) | 64K |
| Coder | `inkling-2-mini-gsq` | `coder`, `code` | ISTA GSQ-RCO IQ3_S (11.4 GB) | 100% GPU (12.6 GB at 64K) | 64K |
| Second ui model | `swift-qwen4-35b-a3b` | `ui-2` | Q4_K_M (35.2 GB in 2 parts, manual download) | MoE experts split GPU/RAM, `--n-cpu-moe 21` | 64K |
| Docs (long-form writing) | `ternary-bonsai-2.5-27b` | `docs` | prism-ml Q2_0-mtp (7.9 GB) | 100% GPU (14.1 GB at 128K) | 128K |
| Fast / vision / extraction | `gemma-4-12b` | `fast`, `vision`, `extraction` | Unsloth UD-Q4_K_XL (~7.5 GB) + mmproj (~175 MB) + MTP drafter | 100% GPU | 128K |

`analyst` stays an alias of the planner: phase 1 tested dedicated analysts and Qwen4 won (84.7 vs 72.6). The roles were chosen by the phase 1 benchmark: results in `benchmark.md`, method and per-model details in `benchmark-methodology.md`. Lineup A (2026-12-17) had gpt-oss-20b as reviewer; it lost to Inkling-2-Mini (74.9 vs 97.6) and was deleted on 2026-12-22.

```
Claude Code (orchestrator)
   │  MCP (stdio)
   ▼
local-llm MCP bridge  ── ~/Projects/llm-workspace/mcp/server.py
   │  HTTP, OpenAI-compatible
   ▼
llama-swap :8080  ── loads/unloads one llama-server at a time
   ├─ qwen4-35b-a3b        (planner / analyst)
   ├─ inkling-2-mini       (reviewer / ui)
   ├─ inkling-2-mini-gsq   (coder)
   ├─ swift-qwen4-35b-a3b  (ui-2)
   ├─ gemma-4-12b          (fast / vision / extraction)
   └─ ternary-bonsai-2.5-27b (docs)
```

Rules this setup follows:

- **One chat model loaded at a time.** llama-swap's default group already enforces this; no `groups:` block is needed yet. Phase 3 adds an always-on CPU group for embeddings.
- **VRAM target: peak ≈ 14.5 GB during a long prompt.** Hyprland, the browser and the compositor take the rest.
- **Disk ≈ 112 GB** for the six models (Qwen4 36 GB, Swift-Qwen4 35 GB, Inkling UD 14 GB, Inkling GSQ 11 GB, Bonsai 8 GB, Gemma 12B 7 GB). Keep the cache on the Linux partition of the SSD: Qwen4 reads its n-gram table from disk during inference.
- **llama.cpp b12969 or newer** (3 Dec 2026, first build with Qwen4 support).
- New flags (`--load-mode`, `--lazy-mode`, `--spec-type draft-mtp`, `--offline`, `--fit`) were checked against build b13423 with `llama-server --help`. Recheck after updating llama.cpp: flags get renamed.

---

## 1. Prerequisites (CachyOS)

```bash
# Driver: CachyOS installs it via chwd. Confirm the card is visible:
nvidia-smi                      # must list the RTX 5070 Ti and a CUDA version

# Toolchain + helpers
sudo pacman -S --needed cuda cmake ninja git base-devel uv github-cli jq

# nvcc lives in /opt/cuda/bin on Arch
fish_add_path /opt/cuda/bin     # fish (CachyOS default); bash: add  export PATH=/opt/cuda/bin:$PATH  to ~/.bashrc
nvcc --version                  # Blackwell needs CUDA 12.8 or newer

# llama-swap is installed to ~/.local/bin (section 3)
fish_add_path ~/.local/bin      # bash: add  export PATH=$HOME/.local/bin:$PATH  to ~/.bashrc

# Layout
mkdir -p ~/Projects/llm-workspace/{src,models,mcp} ~/.config/llama-swap ~/.config/systemd/user ~/.local/bin
```

Install Claude Code if it isn't there yet (native installer), then run `claude` once to sign in:

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

| Path | Holds |
| --- | --- |
| `~/Projects/llm-workspace/src/llama.cpp` | llama.cpp source + `build/bin/llama-server` |
| `~/Projects/llm-workspace/models` | GGUF cache (`LLAMA_CACHE`) |
| `~/Projects/llm-workspace/prefetch.sh` | Download + validate script |
| `~/Projects/llm-workspace/mcp` | MCP bridge (uv project) |
| `~/.config/llama-swap/config.yaml` | llama-swap config |
| `~/.config/llama-swap/env` | `LLAMA_SWAP_API_KEY` (mode 600) |
| `~/.config/systemd/user/llama-swap.service` | Service unit |
| `~/.local/bin/llama-swap` | llama-swap binary |
| `~/.claude/CLAUDE.md` | Orchestration rules for Claude Code |

---

## 2. Build llama.cpp for the RTX 5070 Ti

Build from source with an explicit Blackwell target. Builds that rely on auto-detection (`native`) can end up with no `sm_120` kernels. llama.cpp then offloads nothing and runs on the CPU without any error.

```bash
cd ~/Projects/llm-workspace/src
git clone https://github.com/ggml-org/llama.cpp.git
cd llama.cpp

cmake -B build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release \
  -DGGML_CUDA=ON \
  -DGGML_NATIVE=ON \
  -DCMAKE_CUDA_ARCHITECTURES=120 \
  -DLLAMA_CURL=ON

cmake --build build -j"$(nproc)" --target llama-server llama-cli llama-bench

./build/bin/llama-server --version      # must be b12969 or newer
```

- `CMAKE_CUDA_ARCHITECTURES=120`: write the number. `sm_120` makes nvcc fail with `Unsupported gpu architecture 'compute_sm_120'`.
- `GGML_NATIVE=ON`: tunes the CPU path for the 9700X (AVX-512). This matters because the MoE expert layers run on the CPU.
- `LLAMA_CURL=ON`: enables `-hf` downloads.
- `llama-bench`: built now because phase 1 uses it.
- If nvcc rejects your GCC version: add `-DCMAKE_CUDA_HOST_COMPILER=/usr/bin/g++-<N>` with the GCC version the `cuda` package depends on (`pacman -Si cuda`).
- If you later mix different K and V cache types (e.g. `-ctk q8_0 -ctv q4_0`), rebuild with `-DGGML_CUDA_FA_ALL_QUANTS=ON`. Without it, that combination silently falls back to CPU attention. This guide uses matching `q8_0`/`q8_0`, which the default build covers.

Update later:

```bash
cd ~/Projects/llm-workspace/src/llama.cpp && git pull \
  && cmake --build build -j"$(nproc)" --target llama-server llama-cli llama-bench \
  && systemctl --user restart llama-swap
```

---

## 3. Install llama-swap

Use the prebuilt release binary. Building from source needs Go and Node and gains you nothing here.

```bash
cd /tmp
gh release download --repo mostlygeek/llama-swap --pattern '*linux_amd64*' --clobber
tar -xzf ./*linux_amd64*.tar.gz llama-swap      # if the layout differs: tar -tzf <archive> and extract by path
install -m 755 llama-swap ~/.local/bin/llama-swap
llama-swap -version
```

Endpoints used later:

| Endpoint | Does |
| --- | --- |
| `GET /v1/models` | Lists configured model ids + aliases |
| `POST /v1/chat/completions` | OpenAI-compatible chat; `model` chooses which backend gets loaded |
| `GET /running` | Shows the model currently loaded |
| `POST /api/models/unload` | Unloads everything |
| `POST /api/models/unload/<id>` | Unloads one model |
| `GET /logs/stream` | Live logs (handy while tuning) |
| `GET /upstream/<id>/...` | Talks to one llama-server directly (`/health`, `/props`, its web UI) |

---

## 4. Download and validate each model

Download each model once, outside llama-swap. A 36 GB download would run past llama-swap's health-check timeout. llama-swap also runs with `--offline` (section 5), so it never starts re-downloading in the middle of a session.

The script pulls each model using the flags llama-swap will use, waits until the model serves, sends one prompt, prints tokens/s, and shuts the model down.

`~/Projects/llm-workspace/prefetch.sh`

```bash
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
```

```bash
chmod +x ~/Projects/llm-workspace/prefetch.sh
~/Projects/llm-workspace/prefetch.sh gemma     # smallest first: proves the build and the CUDA path
~/Projects/llm-workspace/prefetch.sh           # then the rest (~57 GB total)
```

What to check in `/tmp/prefetch-<id>.log`:

- `CUDA0` buffers with real sizes. If you only see `CPU` buffers, the build has no `sm_120` kernels; go back to section 2.
- **Gemma:** the log should mention the MTP drafter and the mmproj loading. If the drafter isn't found for that quant, drop the two `--spec-*` flags (here and in the config).
- **Qwen4:** `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` keeps the 11.5 GB n-gram table on the SSD. The table is the model's second GGUF file (tensor `per_layer_token_embd`); all three flags exist in build b13423. If your build rejects a flag, run `llama-server --help | grep -iE 'load-mode|lazy|engram|ple'` and use the flags your build lists.
- **gpt-oss:** the answer can come back empty if all 1024 tokens went to reasoning. The tok/s line is what matters here.

---

## 5. llama-swap config

`~/.config/llama-swap/config.yaml`

```yaml
# llama-swap config — lineup A
# Models are fetched once by ~/Projects/llm-workspace/prefetch.sh; --offline stops any re-download here.
healthCheckTimeout: 300
logLevel: info
startPort: 10001

apiKeys:
  - "${env.LLAMA_SWAP_API_KEY}"
macros:
  "server": "${env.HOME}/Projects/llm-workspace/src/llama.cpp/build/bin/llama-server"
  "common": "--host 127.0.0.1 --offline --jinja -fa on --threads 8 --cors-origins http://127.0.0.1:8080,http://localhost:8080 --no-cors-credentials"
models:
  # Planner / architect — MoE (3B active). Experts split GPU/RAM, n-gram table read from SSD.
  "qwen4-35b-a3b":
    name: "Qwen4 35B-A3B — planner"
    aliases: ["planner", "architect", "analyst"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL
      --load-mode mmap --lazy-mode on
      -ot per_layer_token_embd=CPU
      --n-cpu-moe 25
      --no-mmproj
      -c 131072 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0
  # Fast / docs / vision — fully on GPU, MTP speculative decoding, vision always on (mmproj ~175 MB).
  "gemma-4-12b":
    name: "Gemma 4 12B — fast"
    aliases: ["fast", "vision", "extraction"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL
      --spec-type draft-mtp --spec-draft-n-max 4
      -c 131072 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 64

  # Reviewer + ui — Inkling-2-Mini UD (MoE 26B / 3.4B active), all on GPU (14.4 GB at 64K).
  # Phase 1: reviewer 97.6 (found 97 % of planted defects), ui 84.1. Verbose: give it token room.
  "inkling-2-mini":
    name: "Inkling-2-Mini UD — reviewer, ui"
    aliases: ["reviewer", "review", "ui"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -m ${env.HOME}/Projects/llm-workspace/models/manual/inkling-2-mini/Inkling-2-Mini-UD-Q3_K_XL.gguf
      --no-mmproj
      -fitt 1536
      -c 65536 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0

  # Coder — Inkling-2-Mini GSQ-RCO IQ3_S, all on GPU (12.6 GB at 64K, ~100–120 tok/s).
  # Phase 1: coder 82.5, best on concurrency; weak on bare-metal (ask ui-2 for a second attempt there).
  "inkling-2-mini-gsq":
    name: "Inkling-2-Mini GSQ — coder"
    aliases: ["coder", "code"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF:IQ3_S
      --no-mmproj
      -fitt 1536
      -c 65536 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0

  # Second ui model — Swift-Qwen4 35B-A3B Q4_K_M, experts split GPU/RAM (14.3 GB at 64K).
  # Phase 1: ui 88.5 (best), coder 80.3 (only pass on the QEMU kernel and ksnprintf tasks).
  "swift-qwen4-35b-a3b":
    name: "Swift-Qwen4 35B-A3B — ui-2"
    aliases: ["ui-2"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -m ${env.HOME}/Projects/llm-workspace/models/manual/swift-qwen4-35b-a3b/Swift-Qwen4-35B-A3B-Q4_K_M-00001-of-00002.gguf
      --load-mode mmap --lazy-mode on
      -ot per_layer_token_embd=CPU
      --n-cpu-moe 21
      --no-mmproj
      -c 65536 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0

  # Docs — Ternary Bonsai 2.5 27B (ternary Qwen3.8-27B, 1.76 bpw), dense, all on GPU (14.2 GB at 128K).
  # Phase 1: best document writer (92.1 on the 10 docs tasks) but slow (~65 s per answer, ~47 tok/s at 128K), text only.
  "ternary-bonsai-2.5-27b":
    name: "Ternary Bonsai 2.5 27B — docs"
    aliases: ["docs"]
    ttl: 1800
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0-mtp
      -fitt 1536
      -c 131072 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0
```

Why each choice:

- **`-fa on`, not a bare `--flash-attn`.** Current llama.cpp expects `on|off|auto` after the flag. It already defaults to `auto`; `on` just makes it explicit.
- **`--port ${PORT}` in every `cmd`.** It is not in the macro, because it's only documented as assigned per model.
- **Comments only on their own lines.** Inside `cmd`, only whole-line comments are documented.
- **Sampling** follows the model cards' thinking-mode defaults. The MCP bridge (section 8) overrides it per request when reasoning is turned off.
- **Reasoning effort is set per request** by the bridge (`chat_template_kwargs`), not in `cmd`. That way one loaded model serves both quick and deep calls without a reload.
- **Gemma has no separate vision entry.** Unlike the old plan, its encoder-free mmproj is tiny, so vision stays on in the main entry.
- **Reviewer, coder and ui models run at 64K context.** A high-effort review of a ~10K-token file used 16–20K tokens on reasoning alone. 64K leaves room for the file plus `max_tokens` ≈ 32K. This is also the context they were benchmarked at.
- **Inkling entries use `-fitt 1536`** (llama.cpp auto-fit, 1.5 GB kept free) instead of a fixed layer split; both fit fully on the GPU at 64K. Swift-Qwen4 uses `--n-cpu-moe 21`, the value the phase 1 fit found for a 14.5 GB peak.
- **Inkling thinks long.** Its template defaults to thinking level 0.9 (`high`); phase 1 measured it there. Median output was 11–25K tokens on planning, review and code tasks and much more on ui work, so give it `max_tokens` ≈ 32K and time.
- **`--threads 8`** matches the 9700X's 8 physical cores.
- **`apiKeys`**: every request must send `Authorization: Bearer <key>`. The key comes from `~/.config/llama-swap/env` through the unit's `EnvironmentFile=` (section 6). Listening on 127.0.0.1 keeps the LAN out; the key also keeps out other local users and web pages.
- **`--cors-origins` / `--no-cors-credentials`**: only pages served by llama-swap itself may call a model from a browser, and without credentials.

---

## 6. Run llama-swap as a user service

Create the API key first. The unit loads it with `EnvironmentFile=`, and the MCP bridge gets the same key (section 9).

```bash
(umask 077; printf 'LLAMA_SWAP_API_KEY=%s\n' "$(openssl rand -hex 32)" > ~/.config/llama-swap/env)
```

`~/.config/systemd/user/llama-swap.service`

```ini
[Unit]
Description=llama-swap local model router
# No After=default.target: WantedBy=default.target already orders it, and both together form a cycle.
# Stop restart-looping on a broken config (RestartSec=5 alone never hits the default limit).
StartLimitIntervalSec=60
StartLimitBurst=3

[Service]
Environment=LLAMA_CACHE=%h/Projects/llm-workspace/models
ExecStart=%h/.local/bin/llama-swap --config %h/.config/llama-swap/config.yaml --listen 127.0.0.1:8080 --watch-config
Restart=on-failure
RestartSec=5
EnvironmentFile=%h/.config/llama-swap/env

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now llama-swap
journalctl --user -u llama-swap -f          # logs
```

- `--watch-config`: edits to `config.yaml` apply without restarting the service.
- `EnvironmentFile=`: supplies `LLAMA_SWAP_API_KEY` for `${env.LLAMA_SWAP_API_KEY}` in `config.yaml`. Restart the service after changing the key.
- `StartLimitBurst=3` in 60 s: a broken config stops the service instead of restarting it every 5 s. After fixing it: `systemctl --user reset-failed llama-swap && systemctl --user start llama-swap`.
- `--listen 127.0.0.1:8080`: local only. Nothing on the LAN can reach the models.
- Only needed if you want it running with no graphical login: `loginctl enable-linger "$USER"`.

---

## 7. Verify and tune VRAM

### 7.1 Smoke test

Every call to llama-swap needs the key. Load it into the shell first (fish: `set -x LLAMA_SWAP_API_KEY (sed -n 's/^LLAMA_SWAP_API_KEY=//p' ~/.config/llama-swap/env)`):

```bash
export LLAMA_SWAP_API_KEY="$(sed -n 's/^LLAMA_SWAP_API_KEY=//p' ~/.config/llama-swap/env)"

curl -s -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" localhost:8080/v1/models | jq -r '.data[].id'

curl -s -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" localhost:8080/v1/chat/completions -H 'Content-Type: application/json' -d '{
  "model": "planner",
  "messages": [{"role":"user","content":"List 3 failure modes of a write-ahead log. One line each."}],
  "chat_template_kwargs": {"reasoning_effort": "low"},
  "max_tokens": 2048
}' | jq -r '.choices[0].message.content, "gen tok/s: \(.timings.predicted_per_second)"'

curl -s -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" localhost:8080/running | jq
```

### 7.2 Watch VRAM under a long prompt

The VRAM number that counts is the one during a long prompt, not right after the model loads. Open a second terminal:

```bash
watch -n1 'nvidia-smi --query-gpu=memory.used,memory.total,utilization.gpu --format=csv,noheader'
```

Then send a long prompt to the model you're tuning (~60K tokens here, built from llama.cpp's own sources):

```bash
MODEL=planner
cat ~/Projects/llm-workspace/src/llama.cpp/src/*.cpp | head -c 240000 > /tmp/long.txt
jq -n --arg m "$MODEL" --rawfile t /tmp/long.txt \
  '{model:$m, max_tokens:512, chat_template_kwargs:{reasoning_effort:"low"},
    messages:[{role:"user", content:("Summarise the main components in this code in 10 bullets.\n\n" + $t)}]}' \
| curl -s -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" localhost:8080/v1/chat/completions -H 'Content-Type: application/json' -d @- \
| jq '{prompt_tok_s: .timings.prompt_per_second, gen_tok_s: .timings.predicted_per_second, prompt_tokens: .usage.prompt_tokens}'
```

### 7.3 Tuning knobs

Goal: peak VRAM ≈ 14.5 GB during a long prompt, with no compositor stutter. Edit `config.yaml`; `--watch-config` reloads it. Unload the model so it restarts with the new flags: `curl -X POST -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" localhost:8080/api/models/unload`.

| Model | Knob | VRAM too high / OOM | VRAM left over |
| --- | --- | --- | --- |
| `qwen4-35b-a3b` | `--n-cpu-moe` (expert layers kept in RAM, out of 40) | raise by 2 | lower by 2 (more experts on GPU = faster) |
| `qwen4-35b-a3b` | `-c` | 128K → 64K saves ~0.7 GB of q8 KV | 256K costs ~1.3 GB more; raise `--n-cpu-moe` by ~3 |
| `gpt-oss-20b` | `-c` | 64K → 32K (then whole-file reviews no longer fit at effort high) | keep 64K |
| `gemma-4-12b` | `-c`, MTP | drop `--spec-*` (frees the drafter) or 128K → 64K | keep 128K |

Optional for Qwen4, once tuned: add `--spec-type draft-mtp --spec-draft-n-max 2` for MTP speculative decoding. The MTP head costs VRAM, so you'll probably need to raise `--n-cpu-moe` again. Keep it only if gen tok/s actually goes up.

Write down the final numbers (VRAM peak, prompt tok/s, gen tok/s per model). Phase 1 starts from them.

---

## 8. MCP bridge for Claude Code

A small Python MCP server (stdio) that exposes the local models to Claude Code as tools:

- **Role names**: Claude asks for `planner`, `analyst` (same model as planner), `reviewer`, `coder`, `ui`, `ui-2`, `fast`, `vision`, `extraction` or `docs`.
- **One effort scale** (`off/low/medium/high/max`), mapped to each model's own reasoning levels.
- **Files read on the server side**: Claude passes absolute paths instead of pasting file contents into the call.
- **Streaming with progress notifications**, so a long generation isn't mistaken for a dead call.
- **API key**: sends `LLAMA_SWAP_API_KEY` as a bearer token; a 401 error names the variable.
- **A metadata line** on every answer: model, effort, tokens, tok/s, wall time, truncation warning.
- **A context check**: the prompt plus inlined files is estimated before sending; too large is refused, and `max_tokens` is clamped to what is left of the model's context.
- **File reads limited to allowed roots** (`LOCAL_LLM_FILE_ROOTS`, colon-separated, default `~/Projects`), so a stray path can't ship `~/.ssh` to a model.

### 8.1 Project

```bash
cd ~/Projects/llm-workspace/mcp
uv init --bare --python 3.13
uv add "mcp[cli]>=2.3.0" httpx      # mcp 2: FastMCP is now MCPServer
```

### 8.2 `~/Projects/llm-workspace/mcp/server.py`

```python
"""local-llm MCP bridge: lets Claude Code delegate tasks to local models behind llama-swap.

Requires mcp>=2 (MCPServer, formerly FastMCP). Env: LLAMA_SWAP_URL, LLAMA_SWAP_API_KEY, LOCAL_LLM_FILE_ROOTS.
"""

from __future__ import annotations

import json
import logging
import os
import time
from pathlib import Path
from typing import Literal

import httpx
from mcp.server.mcpserver import Context, MCPServer

BASE_URL = os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:8080").rstrip("/")
API_KEY = os.environ.get("LLAMA_SWAP_API_KEY", "")                              # llama-swap apiKeys
MAX_FILE_BYTES = int(os.environ.get("LOCAL_LLM_MAX_FILE_BYTES", "400000"))      # per file
MAX_RETURN_CHARS = int(os.environ.get("LOCAL_LLM_MAX_RETURN_CHARS", "60000"))   # keep tool output sane
PROGRESS_EVERY = 64                                                               # tokens between progress pings
FILE_ROOTS = [Path(r).expanduser().resolve()
              for r in os.environ.get("LOCAL_LLM_FILE_ROOTS", "~/Projects").split(":") if r]
CHARS_PER_TOKEN = 3                     # conservative: real text averages ~4 chars/token
CTX_MARGIN = 1024                       # room for chat template + a minimal answer

ROLES: dict[str, str] = {
    "planner": "qwen4-35b-a3b",
    "architect": "qwen4-35b-a3b",
    "analyst": "qwen4-35b-a3b",         # phase 1 kept the planner as analyst (84.7 vs 72.6)
    "reviewer": "inkling-2-mini",       # phase 1: 97.6 (gpt-oss-20b 74.9)
    "coder": "inkling-2-mini-gsq",      # phase 1: 82.5, best on concurrency; weak on bare-metal
    "ui": "inkling-2-mini",
    "ui-2": "swift-qwen4-35b-a3b",      # phase 1 ui score 88.5; also a second opinion on bare-metal code
    "fast": "gemma-4-12b",
    "vision": "gemma-4-12b",
    "extraction": "gemma-4-12b",       # phase 1: F1 98.1
    "docs": "ternary-bonsai-2.5-27b",   # phase 1: best document writer (92.1), slow (~65 s), text only
}

# Must match -c in config.yaml.
MODEL_CTX: dict[str, int] = {
    "qwen4-35b-a3b": 131072,
    "gemma-4-12b": 131072,
    "inkling-2-mini": 65536,
    "inkling-2-mini-gsq": 65536,
    "swift-qwen4-35b-a3b": 65536,
    "ternary-bonsai-2.5-27b": 131072,
}

Effort = Literal["off", "low", "medium", "high", "max"]

# Each model family names its reasoning levels differently; one scale maps onto all of them.
# Gemma has no entry: it takes no reasoning setting, so effort is ignored for fast/vision.
EFFORT_KWARGS: dict[str, dict[str, dict]] = {
    "qwen4-35b-a3b": {
        # Qwen4's chat template accepts only xhigh, high, low and off; there is no medium level.
        # llama-server sends enable_thinking=true by default, and the template rejects that with "off".
        "off": {"enable_thinking": False, "reasoning_effort": "off"},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "high"},
        "high": {"reasoning_effort": "high"},
        "max": {"reasoning_effort": "xhigh"},
    },
    # Inkling's template maps names to a 0-0.99 thinking level (none 0, low 0.2, medium 0.7,
    # high 0.9, max 0.99); with no setting it uses 0.9, which is what phase 1 measured.
    "inkling-2-mini": {
        "off": {"reasoning_effort": "none"},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "medium"},
        "high": {"reasoning_effort": "high"},
        "max": {"reasoning_effort": "max"},
    },
    # Same mapping as the bench's qwen3.8 family (Bonsai is a ternary Qwen3.8-27B).
    "ternary-bonsai-2.5-27b": {
        "off": {"enable_thinking": False},
        "low": {"reasoning_effort": "low"},
        "medium": {"reasoning_effort": "medium"},
        "high": {"reasoning_effort": "xhigh"},
        "max": {"reasoning_effort": "xhigh"},
    },
}

EFFORT_KWARGS["inkling-2-mini-gsq"] = EFFORT_KWARGS["inkling-2-mini"]
EFFORT_KWARGS["swift-qwen4-35b-a3b"] = EFFORT_KWARGS["qwen4-35b-a3b"]   # same Qwen4 template

# Model-card sampling for Qwen with thinking off (the config.yaml defaults are the thinking-mode ones).
QWEN_NON_THINKING = {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "min_p": 0.0, "presence_penalty": 1.5}

# httpx logs every request at INFO; keep stderr quiet unless something is wrong
logging.getLogger("httpx").setLevel(logging.WARNING)

mcp = MCPServer("local-llm")


def _resolve(model: str) -> str:
    return ROLES.get(model, model)


def _http() -> httpx.AsyncClient:
    # read=None: a swap + long reasoning run can take many minutes; streaming keeps it alive.
    headers = {"Authorization": f"Bearer {API_KEY}"} if API_KEY else {}
    return httpx.AsyncClient(base_url=BASE_URL, headers=headers,
                             timeout=httpx.Timeout(connect=10, read=None, write=60, pool=10))


def _inline_files(paths: list[str]) -> str:
    blocks = []
    for raw in paths:
        p = Path(raw).expanduser()
        if not p.is_absolute():
            raise ValueError(f"use absolute paths (got {raw!r})")
        p = p.resolve()  # follow symlinks before the root check
        if not any(p.is_relative_to(root) for root in FILE_ROOTS):
            raise ValueError(f"{p} is outside LOCAL_LLM_FILE_ROOTS ({':'.join(map(str, FILE_ROOTS))})")
        if not p.is_file():
            raise ValueError(f"not a file: {p}")
        size = p.stat().st_size
        if size > MAX_FILE_BYTES:
            raise ValueError(f"{p} is {size} bytes; limit is {MAX_FILE_BYTES} (LOCAL_LLM_MAX_FILE_BYTES)")
        blocks.append(f'<file path="{p}">\n{p.read_text(encoding="utf-8", errors="replace")}\n</file>')
    return "\n\n".join(blocks)


def _build_body(model_id: str, prompt: str, system: str | None, files: list[str] | None,
                effort: Effort, max_tokens: int) -> dict:
    user = f"{_inline_files(files)}\n\n{prompt}" if files else prompt
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": user}]
    ctx_size = MODEL_CTX.get(model_id)
    if ctx_size:
        est = (len(user) + len(system or "")) // CHARS_PER_TOKEN
        if est > ctx_size - CTX_MARGIN:
            raise ValueError(f"prompt is ~{est} tokens; {model_id} context is {ctx_size}. "
                             "Send fewer or smaller files, or use a model with more context.")
        max_tokens = min(max_tokens, ctx_size - est)
    body: dict = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    kwargs = EFFORT_KWARGS.get(model_id, {}).get(effort)
    if kwargs:
        body["chat_template_kwargs"] = kwargs
    if effort == "off" and "qwen" in model_id:   # qwen4-*, swift-qwen4-*
        body.update(QWEN_NON_THINKING)
    return body


async def _complete(body: dict, ctx: Context | None) -> dict:
    """Stream one chat completion; return answer, reasoning and stats."""
    answer, reasoning = [], []
    finish, usage, timings = None, {}, {}
    n_tokens = 0
    t0 = time.monotonic()
    if ctx is not None:
        # No tokens stream during a model swap or prompt processing; ping once so the call shows life.
        await ctx.report_progress(progress=0, total=body["max_tokens"],
                                  message=f"{body['model']}: loading / processing prompt")
    async with _http() as client:
        async with client.stream("POST", "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                text = (await r.aread()).decode(errors="replace")
                hint = " (check LLAMA_SWAP_API_KEY)" if r.status_code == 401 else ""
                raise RuntimeError(f"HTTP {r.status_code} from llama-swap{hint}: {text[:2000]}")
            async for line in r.aiter_lines():
                if not line.startswith("data: "):
                    continue
                payload = line[6:].strip()
                if payload == "[DONE]":
                    break
                chunk = json.loads(payload)
                usage = chunk.get("usage") or usage
                timings = chunk.get("timings") or timings
                for choice in chunk.get("choices", []):
                    delta = choice.get("delta", {})
                    if delta.get("content"):
                        answer.append(delta["content"])
                        n_tokens += 1
                    if delta.get("reasoning_content"):
                        reasoning.append(delta["reasoning_content"])
                        n_tokens += 1
                    finish = choice.get("finish_reason") or finish
                if ctx is not None and n_tokens and n_tokens % PROGRESS_EVERY == 0:
                    await ctx.report_progress(progress=n_tokens, total=body["max_tokens"],
                                              message=f"{body['model']}: {n_tokens} tokens")
    return {
        "answer": "".join(answer),
        "reasoning": "".join(reasoning),
        "finish": finish,
        "usage": usage,
        "timings": timings,
        "wall_s": time.monotonic() - t0,
    }


def _format(model_id: str, effort: str, res: dict, include_reasoning: bool) -> str:
    u, t = res["usage"], res["timings"]
    meta = (f"[model={model_id} effort={effort} finish={res['finish']} "
            f"prompt_tokens={u.get('prompt_tokens')} completion_tokens={u.get('completion_tokens')} "
            f"prompt_tok_s={t.get('prompt_per_second', 0):.0f} gen_tok_s={t.get('predicted_per_second', 0):.1f} "
            f"wall_s={res['wall_s']:.0f}]")
    if res["finish"] == "length":
        meta += "\nWARNING: hit max_tokens — the answer may be cut off; retry with a larger max_tokens or lower effort."
    if not res["answer"].strip():
        meta += "\nWARNING: empty answer (all tokens went to reasoning?)."
    out = res["answer"]
    if include_reasoning and res["reasoning"]:
        out = f"<reasoning>\n{res['reasoning']}\n</reasoning>\n\n{out}"
    if len(out) > MAX_RETURN_CHARS:
        out = out[:MAX_RETURN_CHARS] + f"\n…[truncated {len(out) - MAX_RETURN_CHARS} chars]"
    return f"{meta}\n\n{out}"


@mcp.tool()
async def ask_local(
    ctx: Context,
    prompt: str,
    model: str = "planner",
    system: str | None = None,
    files: list[str] | None = None,
    effort: Effort = "medium",
    max_tokens: int = 16384,
    include_reasoning: bool = False,
) -> str:
    """Send one task to a local model and return its answer.

    model: role — planner / analyst (Qwen4 35B-A3B, 128K ctx), reviewer / ui (Inkling-2-Mini UD,
           64K ctx, verbose), coder (Inkling-2-Mini GSQ, 64K), ui-2 (Swift-Qwen4, 64K),
           fast / vision / extraction (Gemma 4 12B, 128K ctx, best for summarising big files),
           docs (Ternary Bonsai 27B, 128K, best long-form writer, ~1 min per answer)
           — or a raw llama-swap model id.
    max_tokens: clamped to the model's context minus the prompt. Effort high on a whole file
                can spend 16–20K tokens on reasoning alone: use ~32768 there.
    files: ABSOLUTE paths; contents are inlined server-side (don't paste file contents into prompt).
    effort: off | low | medium | high | max — mapped to each model's reasoning levels.
    Switching to a model that isn't loaded costs a swap (tens of seconds to a few minutes): batch calls per model.
    Output is a draft from a weaker model: verify before relying on it.
    """
    model_id = _resolve(model)
    try:
        body = _build_body(model_id, prompt, system, files, effort, max_tokens)
        res = await _complete(body, ctx)
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL} (systemctl --user status llama-swap)"
    except httpx.HTTPError as e:
        return f"ERROR: request to llama-swap failed ({type(e).__name__}: {e}); model crashed or was unloaded? journalctl --user -u llama-swap -e"
    except (ValueError, RuntimeError) as e:  # ValueError includes json.JSONDecodeError
        return f"ERROR: {e}"
    return _format(model_id, effort, res, include_reasoning)


@mcp.tool()
async def ask_panel(
    ctx: Context,
    prompt: str,
    models: list[str] | None = None,
    system: str | None = None,
    files: list[str] | None = None,
    effort: Effort = "high",
    max_tokens: int = 32768,
) -> str:
    """Ask several local models the same question, one after another, for independent opinions.

    Each model is loaded in turn (one swap per model). Use for second opinions on designs or reviews.
    """
    sections = []
    for m in models or ["reviewer", "planner"]:
        model_id = _resolve(m)
        try:
            body = _build_body(model_id, prompt, system, files, effort, max_tokens)
            res = await _complete(body, ctx)
            sections.append(f"## {m}\n\n{_format(model_id, effort, res, False)}")
        except httpx.ConnectError:
            return f"ERROR: llama-swap not reachable at {BASE_URL}"
        except httpx.HTTPError as e:
            sections.append(f"## {m}\n\nERROR: request failed ({type(e).__name__}: {e})")
        except (ValueError, RuntimeError) as e:
            sections.append(f"## {m}\n\nERROR: {e}")
    return "\n\n---\n\n".join(sections)


@mcp.tool()
async def local_status() -> str:
    """Show which local models exist (with aliases) and which one is loaded right now."""
    try:
        async with _http() as c:
            rm, rr = await c.get("/v1/models"), await c.get("/running")
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL}"
    for r in (rm, rr):
        if r.status_code != 200:
            hint = " (check LLAMA_SWAP_API_KEY)" if r.status_code == 401 else ""
            return f"ERROR: HTTP {r.status_code} from {r.request.url.path}{hint}: {r.text[:300]}"
    models, running = rm.json(), rr.json()
    roles = "\n".join(f"  {r} -> {m}" for r, m in ROLES.items())
    ids = "\n".join(f"  {m['id']}" for m in models.get("data", []))
    return f"Roles:\n{roles}\n\nConfigured models:\n{ids}\n\nRunning:\n{json.dumps(running, indent=2)}"


@mcp.tool()
async def unload_local(model: str | None = None) -> str:
    """Unload one local model (role or id), or all of them when model is omitted, to free VRAM."""
    path = "/api/models/unload" if model is None else f"/api/models/unload/{_resolve(model)}"
    try:
        async with _http() as c:
            r = await c.post(path)
    except httpx.ConnectError:
        return f"ERROR: llama-swap not reachable at {BASE_URL}"
    return f"HTTP {r.status_code}: {r.text[:500]}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
```

### 8.3 Test it outside Claude Code

```bash
cd ~/Projects/llm-workspace/mcp
# needs LLAMA_SWAP_API_KEY in the environment (section 7.1)
uv run mcp dev server.py      # opens the MCP Inspector; call local_status, then ask_local with model=fast
```

---

## 9. Register the bridge in Claude Code

User scope, so it's available in every project. `--env` must not come directly before the server name, which is why `--transport stdio` sits between them.

```bash
claude mcp add --scope user \
  --env LLAMA_SWAP_URL=http://127.0.0.1:8080 \
  --env LOCAL_LLM_FILE_ROOTS="$HOME/Projects" \
  --env LLAMA_SWAP_API_KEY="$(sed -n 's/^LLAMA_SWAP_API_KEY=//p' ~/.config/llama-swap/env)" \
  --transport stdio local-llm \
  -- uv --directory "$HOME/Projects/llm-workspace/mcp" run server.py

claude mcp list          # local-llm: ✔ Connected
```

`claude mcp add` stores the key in plain text in `~/.claude.json`. Keep that file private; it already holds your Claude login.

Inside Claude Code, run `/mcp` and check that `local-llm` shows a checkmark and four tools.

Timeouts:

- **Per-call limit (`MCP_TOOL_TIMEOUT`)**: about 28 hours when unset, so long calls aren't cut off.
- **Idle timeout**: stdio servers default to 30 minutes. The bridge streams and sends progress pings to stay inside it. If a very slow run (Qwen4 at `max` on a long prompt) still gets dropped, raise `CLAUDE_CODE_MCP_TOOL_IDLE_TIMEOUT` (milliseconds; `0` = no idle limit) in the `env` block of `~/.claude/settings.json`.

---

## 10. Orchestration rules (`~/.claude/CLAUDE.md`)

Claude Code reads this file in every session. Append it to your existing user-level `CLAUDE.md` if you have one.

```markdown
# Local models (local-llm MCP)

Local models run behind llama-swap on this machine (RTX 5070 Ti 16 GB). Only ONE is loaded at a time;
switching costs a swap (seconds for fast/reviewer/coder, ~1 min for planner and ui-2). Tools: `ask_local`, `ask_panel`,
`local_status`, `unload_local`.

## Roles (phase 1 winners, 2026-12-22)
| Role | Model | Context | Speed | Use for |
| --- | --- | --- | --- | --- |
| planner / analyst | Qwen4 35B-A3B | 128K | ~70 tok/s | First-draft plans, architecture options, system design, long-context reading |
| reviewer | Inkling-2-Mini UD | 64K | ~73 tok/s | Independent critique of a plan or code (different vendor from Qwen); found 97 % of planted defects |
| coder | Inkling-2-Mini GSQ | 64K | ~100–120 tok/s | First-draft code, concurrency; weak on bare-metal (ask ui-2 for a second attempt there) |
| ui | Inkling-2-Mini UD | 64K | ~73 tok/s | HTML/CSS/JS drafts; very verbose, give it time |
| ui-2 | Swift-Qwen4 35B-A3B | 64K | ~75 tok/s | Second ui draft (best ui score), second opinion on bare-metal code |
| fast / extraction | Gemma 4 12B, vision | 128K | ~90–180 tok/s | Summaries of big files, short drafts, boilerplate, screenshots/diagrams, entity/relation extraction to JSON |
| docs | Ternary Bonsai 27B | 128K | ~50–85 tok/s, ~1 min per answer | Long-form docs where quality beats speed: READMEs, API references, postmortems, migration guides |
reviewer and ui are the same loaded model, so switching between them costs nothing.

## When to delegate
- Second opinions on designs and plans: `ask_panel` with reviewer + planner, effort high.
- Code drafts: `coder` first; for bare-metal/kernel code also `ui-2`, then I compare.
- Bulk reading/summarising of large local files: `fast`, pass absolute paths in `files`, never paste contents.
- Drafting docs/boilerplate where my review is cheaper than writing it.
- Do NOT delegate final decisions, security-sensitive judgements, or anything the user asked me to do myself.

## How
- Pass ABSOLUTE paths in `files`.
- Batch: do all calls for one model before switching to another. Check `local_status` before a series.
- effort: low for summaries, medium default, high for reviews, max only for hard planning problems.
- Reviews of a whole file at effort high: max_tokens ≈ 32768 (reasoning alone can use 16–20K).
- Read the metadata line: `finish=length` or an empty answer means retry (more max_tokens or less effort).
- Treat outputs as drafts from weaker models: verify claims against the code/docs before using them.
- When reporting back, say which local model contributed what, and which of its points I accepted or rejected and why.

## Standard loop: design review
1. I draft the plan.
2. `ask_panel(models=["reviewer","planner"], effort="high")` with the plan file → independent critiques.
3. I reconcile: accept / reject each point with a reason, update the plan.
4. Optional: `ask_local(model="planner", effort="max")` for an alternative architecture when the plan is contested.
```

### 10.1 First real test

In a project directory, run `claude`, then:

```
Use local_status. Then have the reviewer and analyst critique /absolute/path/to/some-design.md
with ask_panel (effort high), and give me a merged list of issues with your verdict on each.
```

---

## 11. Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| Log shows only `CPU` buffers, very slow | No `sm_120` kernels in the build | Rebuild with `-DCMAKE_CUDA_ARCHITECTURES=120` (section 2) |
| `nvcc fatal: Unsupported gpu architecture 'compute_sm_120'` | Wrote `sm_120` instead of `120` | Use the bare number |
| llama-swap: model fails health check | Download attempted, or slow first load | Run `prefetch.sh <id>`; raise `healthCheckTimeout` |
| `--offline` error: file not in cache | Flags/quant tag differ from what was prefetched | Make `-hf` tags identical in `prefetch.sh` and `config.yaml` |
| Qwen4 rejects `--load-mode` / `--lazy-mode` | Build too old, or flags renamed | Update llama.cpp; check `llama-server --help` |
| OOM / CUDA alloc error under long prompts | KV + compute buffers above budget | Section 7.3: raise `--n-cpu-moe`, lower `-c`, or set `-ngl` |
| Service `failed`, won't restart | Broken config hit the start limit (3 in 60 s) | Fix `config.yaml`, then `systemctl --user reset-failed llama-swap && systemctl --user start llama-swap` |
| Desktop stutters while a model runs | VRAM too close to 16 GB | Target ~14.5 GB peak |
| gpt-oss answers empty | Reasoning used up `max_tokens` | Raise `max_tokens` or lower effort |
| Claude Code: `local-llm` ✘ Failed | Wrong path / uv not on PATH for Claude | `claude mcp get local-llm`; use the absolute path of `uv` (`which uv`) |
| Tool call returns `HTTP 401 … (check LLAMA_SWAP_API_KEY)` | Bridge key differs from `~/.config/llama-swap/env` | `claude mcp remove local-llm --scope user`, then rerun the section 9 command |
| Tool call returns `llama-swap not reachable` | Service down | `systemctl --user status llama-swap`, `journalctl --user -u llama-swap -e` |
| Slow first answer after idle | Model was unloaded by `ttl` | Expected; raise `ttl` for the model you use most |

Maintenance:

- **Update llama.cpp** (section 2), then `systemctl --user restart llama-swap`.
- **Update llama-swap**: rerun section 3, then restart the service.
- **New quant or model**: add it to `prefetch.sh` + `config.yaml`, run `prefetch.sh <id>`, and `--watch-config` picks it up.
- **Free disk**: `du -sh ~/Projects/llm-workspace/models/*`, delete models you've stopped using.

---

## Sources

- llama.cpp `--flash-attn on|off|auto`: https://manpages.debian.org/unstable/llama.cpp-tools/llama-server.1.en.html
- Quantized KV + FA fallback issue: https://github.com/ggml-org/llama.cpp/issues/24485
- Blackwell `sm_120` build flags: https://bestllmfor.com/guides/llama-cpp-cuda-blackwell-sm120-build/ · https://github.com/ggml-org/llama.cpp/issues/20195
- llama-swap README (install, endpoints): https://github.com/mostlygeek/llama-swap
- llama-swap config reference (comments, macros, groups): https://github.com/mostlygeek/llama-swap/blob/main/docs/config.example.yaml
- llama-swap `${env.VAR}` macros: https://deepwiki.com/mostlygeek/llama-swap/3.1-configuration-file-structure
- Qwen4-35B-A3B on 16 GB GPUs (flags, n-cpu-moe, MTP, sampling): https://www.artificialignorance.net/run-qwen4-35b-a3b-8gb-12gb-16gb-gpu/
- Unsloth Qwen4-35B-A3B GGUF (quants, reasoning_effort levels): https://huggingface.co/unsloth/Qwen4-35B-A3B-GGUF
- Qwen4 llama.cpp support date/build: https://enjoy.dev/blog/qwen4-35b-a3b/
- Gemma 4 sampling: https://unsloth.ai/docs/models/gemma-4.md
- Gemma 4 12B MTP drafter in llama.cpp: https://huggingface.co/unsloth/gemma-4-12b-it-GGUF/blob/main/MTP/README.md
- gpt-oss recommended sampling: https://unsloth.ai/docs/new/gpt-oss-how-to-run-and-fine-tune
- Claude Code MCP (add syntax, scopes, timeouts): https://code.claude.com/docs/en/mcp
