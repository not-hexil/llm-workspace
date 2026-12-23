# Local LLM stack — phases 1–4: benchmarking, agentic workflow, RAG, shared graph memory

As of 2026-12-17 · Builds on `local-llm-setup.md` (llama-swap on :8080, `local-llm` MCP bridge, lineup A)

These phases run in priority order. Each one leaves something usable behind, so you can stop after any of them:

| Phase | Delivers | Depends on |
| --- | --- | --- |
| 1. Benchmarking | A measured, per-role model choice, written back into `ROLES` and `config.yaml` | Base stack |
| 2. Agentic workflow | Repeatable multi-model workflows as Claude Code skills | Phase 1 (final roles) |
| 3. RAG | Hybrid search over your repos/notes, usable by Claude and the local models | Base stack; Docker |
| 4. Shared graph memory | A temporal knowledge graph that Claude Code and local agents read and write | Phase 3 (embedder) |

### Decisions to confirm before building

Each phase below is written for the **recommended** option. Nothing here is built until you confirm.

| # | Decision | Recommended | Alternatives |
| --- | --- | --- | --- |
| D1 | Who judges quality in benchmarks | Claude in Claude Code, blind, against a fixed rubric | Local model as judge (cheaper, weaker); you by hand (best, slowest) |
| D2 | Orchestration layer | Claude Code skills + MCP tools (Claude orchestrates) | LangGraph runner for fully-local autonomous runs; both |
| D3 | Container runtime | Docker (`docker compose`) | Rootless Podman (`podman compose`) |
| D4 | Vector store | Qdrant (server, native hybrid dense + sparse with fusion) | LanceDB (embedded, no server); pgvector (if you want Postgres anyway) |
| D5 | Embedder / reranker | Qwen3-Embedding-0.6B + Qwen3-Reranker-0.6B, CPU-only | BGE-M3 + bge-reranker-v2-m3; larger Qwen3-Embedding on GPU (costs VRAM) |
| D6 | Graph memory engine | Graphiti MCP server + FalkorDB | Graphiti + Neo4j; Cognee; mem0 |
| D7 | LLM that extracts entities for the graph | `gemma-4-12b` (fast, smallest swap) | `qwen4-35b-a3b` (better extraction, slower, bigger swap) |
| D8 | Add a dedicated `coder` role | **Confirmed: yes.** Benchmarked in phase 1 with tests that actually run | — |
| D9 | LLM that extracts entities, revisited | Decide after phase 1's extraction run | LFM2.5-24B-A2B if it beats Gemma 4 12B |

---

# Phase 1 — Benchmark models per role

**Goal:** choose each role's model from measurements on *your* tasks, not public leaderboards. Every role is scored on three things:

1. **Quality**: blind rubric scores on 15–25 role-specific tasks.
2. **Speed**: prompt and generation tok/s plus wall time at the real context sizes, through llama-swap, with production flags.
3. **Reliability**: rate of truncated or empty answers, and of broken format.

**Status (2026-12-22): phase 1 is complete.** Results per category are in `benchmark.md`; how the benchmark was run and each model's details are in `benchmark-methodology.md`. Live lineup B:

**2026-12-23:** Inkling UD, Swift-Qwen4 and Ternary Bonsai were removed. Inkling GSQ now also does reviewer and ui, Qwen4 does ui-2, and Gemma 4 12B does docs. The table shows the phase 1 results.

| Role | Model | Phase 1 score |
| --- | --- | --- |
| planner / analyst | qwen4-35b-a3b (UD-Q4_K_XL) | planner 86.7, analyst 84.7 |
| coder | inkling-2-mini-gsq (IQ3_S) | 82.5 (15/18 tests) |
| reviewer | inkling-2-mini (UD-Q3_K_XL) | 97.6 |
| ui | inkling-2-mini (UD-Q3_K_XL) | 84.1 |
| ui-2 | swift-qwen4-35b-a3b (Q4_K_M) | 88.5 |
| fast / vision | gemma-4-12b (UD-Q4_K_XL) | 91.7 |
| docs | ternary-bonsai-2.5-27b (Q2_0-mtp) | 92.1 on document tasks |
| extraction (phase 4 graph memory, D7) | gemma-4-12b (UD-Q4_K_XL) | F1 98.1 |

The candidate tables below are the plan as written before the runs.

## 1.1 Candidates

Fit rule for this machine: 16 GB VRAM + 48 GB RAM, minus ~8 GB for the OS and desktop. Dense models must fit, or nearly fit, on the GPU. MoE models can go up to about 50 GB on disk, because their experts sit in RAM (`--n-cpu-moe`). Repos, tags and sizes below were checked against the Hugging Face file lists on 2026-12-17. Disk for the whole list is about 360 GB: about 305 GB of new downloads on top of the 53 GB already cached (892 GB free).

### Models

| Model | Type (total / active) | Released | Quant(s) to test | Placement | Roles to test it in |
| --- | --- | --- | --- | --- | --- |
| Qwen4-35B-A3B | MoE 35B / 3B (+20B n-gram table) | 2026-12-04 | UD-Q4_K_XL 36.2 GB, UD-IQ4_XS 32.0 GB, UD-Q3_K_XL 30.9 GB (each includes its own 11.5 GB n-gram file) | experts in RAM, n-gram on SSD | planner, analyst (incumbent for both) |
| Qwen4-35B-A3B GSQ-RCO (`ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF`) | same model, ISTA's per-layer quantization | 2026-12 | Q4_K_S 20.9 GB (4-bit A/B vs UD-Q4_K_XL); Q3_K 16.6 GB is ISTA's recommendation. N-gram table separate: BF16 41.0 GB or Q8_0 21.8 GB | experts in RAM, n-gram on SSD | planner (quantization-method A/B vs UD) |
| Qwen3.8-27B | dense 27.8B | 2026-08-14 | UD-Q3_K_XL 13.2 GB | all GPU, tight | analyst |
| Gemma 4 26B A4B | MoE 25.2B / 3.8B | 2026-04 | UD-Q4_K_XL 17.0 GB (planner) · UD-Q3_K_XL 12.9 GB (reviewer; fallback UD-IQ3_XXS 11.4 GB) | small expert offload (Q4) · all GPU (Q3) | planner, reviewer |
| GPT-OSS 20B | MoE 21B / 3.6B | 2025-08 | MXFP4 | all GPU | reviewer (incumbent) |
| Inkling-2-Mini (`unsloth/Inkling-2-Mini-GGUF`) | MoE 26.4B / 3.4B, text + image | 2026-11-20 | UD-Q3_K_XL 13.6 GB (fallback UD-IQ3_XXS 11.7 GB) | all GPU, tight | planner, reviewer, coder |
| Flint-v1.1 (`unsloth/flint-v1.1-GGUF`, lowercase) | MoE 39.8B / 2.5B | 2026-12-02 | UD-IQ3_XXS 14.6 GB vs UD-Q4_K_XL 25.1 GB | IQ3: a few experts in RAM (14.6 GB alone is over the 14.5 GB target) · Q4: experts in RAM | coder |
| Ornith 1.5 35B-A3B (`ornith-ai/Ornith-1.5-35B-A3B-GGUF`) | MoE ~35B / ~3B | 2026-08-18 | Q4_K_M 21.7 GB (no UD quants in the official repo) | experts in RAM | planner, coder |
| Muse-Glimmer-30B (`unsloth/Muse-Glimmer-30B-GGUF`) | dense 29.6B (incl. vision) | 2026-08-10 | UD-Q3_K_XL 13.4 GB | all GPU, tight | reviewer (a third vendor) |
| LFM2.5-24B-A2B (`unsloth/LFM2.5-24B-A2B-GGUF`) | MoE 24B / 2B, **text only**, always reasons | 2026-10-13 | UD-Q3_K_XL 11.0 GB (all GPU) · UD-Q4_K_XL 14.9 GB (needs a few experts in RAM) | GPU | fast / docs (no vision tasks), extraction (graph memory D7) |
| Gemma 4 12B | dense 12B | 2026-04 | UD-Q4_K_XL, Q8_0 | all GPU | fast / docs / vision, extraction (incumbent for both) |
| Swift-Qwen4-35B-A3B (`ukisai/Swift-Qwen4-35B-A3B-GGUF`) | Qwen4 fine-tune, ~50% fewer thinking tokens (vendor claim) | 2026-12 | Q4_K_M 35.2 GB (incl. n-gram file) | experts in RAM, n-gram on SSD | planner, coder, analyst, ui |
| Ternary Bonsai 2.5 27B (`prism-ml/Ternary-Bonsai-2.5-27B-GGUF`) | ternary Qwen3.8-27B, 1.76 bpw, with MTP head | 2026-11 | Q2_0-mtp 7.9 GB | all GPU | analyst, reviewer, docs |
| Inkling-2-Mini GSQ-RCO (`ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF`) | ISTA quant of Inkling | 2026-11-26 | IQ3_S 11.4 GB | all GPU | coder, reviewer (A/B vs UD) |
| Nanbeige4.3-3B (`Nanbeige/Nanbeige4.3-3B-GGUF`) | dense 3B, QAT quants, text only | 2026-12-08 | Q8_0 | all GPU | docs, extraction (speed floor) |
| Gemma 4 E2B (`unsloth/gemma-4-E2B-it-GGUF`) | dense 2.3B effective (5.1B with embeddings), vision | 2026-04 | Q8_0 5.1 GB + mmproj 1.0 GB | all GPU | fast / docs / vision, extraction (speed floor) |

### Per role

| Role | Incumbent | Challengers |
| --- | --- | --- |
| planner | Qwen4-35B-A3B (UD-Q4_K_XL) | Qwen4-35B-A3B GSQ-RCO, Inkling-2-Mini, Gemma 4 26B A4B, Ornith 1.5 |
| analyst | Qwen4-35B-A3B (alias of the planner) | Qwen3.8-27B (Q3, all GPU) |
| reviewer | GPT-OSS 20B | Gemma 4 26B A4B (all GPU), Muse-Glimmer-30B, Inkling-2-Mini |
| coder (confirmed) | — (decided by phase 1) | Flint-v1.1, Inkling-2-Mini, Ornith 1.5 |
| ui (new: tasteful HTML/CSS, rendered and judged on screenshots) | — | Qwen4-35B-A3B, Swift-Qwen4, Gemma 4 26B A4B, Muse-Glimmer-30B, Inkling-2-Mini, Ornith 1.5 |
| fast / docs / vision | Gemma 4 12B | Gemma 4 E2B; LFM2.5-24B-A2B, Nanbeige4.3-3B, Ternary Bonsai 2.5 (docs tasks only) |
| extraction (graph memory, D7) | Gemma 4 12B | LFM2.5-24B-A2B, Gemma 4 E2B, Nanbeige4.3-3B |
| embedder (phase 3) | Qwen3-Embedding-0.6B | BGE-M3 |
| reranker (phase 3) | Qwen3-Reranker-0.6B | bge-reranker-v2-m3 |

Order of work: the planner, analyst and reviewer roles first, then coder, then fast and extraction. The embedder and reranker are tested with the retrieval eval in phase 3 (§3.5), not with `run.py`.

### Example challenger entries

The entries below are written out in full as a pattern. Every other challenger follows the same shape: dense models get no `-ngl` (auto-fit places the layers), and MoE models get a `--n-cpu-moe` start value that you tune as in setup §7.3.

Add the challengers to `prefetch.sh` and to `config.yaml` (as a separate block you can delete after phase 1). Repos and tags in §1.1 were checked on Hugging Face on 2026-12-17. Keep each `repo:TAG` identical in both files.

```yaml
  # ---- Phase 1 challengers (remove after benchmarking) ----
  "gemma-4-26b-a4b":
    ttl: 600
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q4_K_XL
      --n-cpu-moe 8
      --no-mmproj
      -c 32768 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 64

  # Same model as the planner, ISTA-DASLab quantization. Not loadable with -hf: the repo ships
  # the n-gram table separately, so download by hand (see the notes below) and load with -m + --ple.
  "qwen4-35b-a3b-gsq":
    ttl: 600
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -m ${env.HOME}/Projects/llm-workspace/models/gsq/Qwen4-35B-A3B-GSQ-RCO-Q4_K_S-00001-of-00002.gguf
      --ple ${env.HOME}/Projects/llm-workspace/models/gsq/ngram/Qwen4-35B-A3B-ngram-BF16.gguf
      --load-mode mmap --lazy-mode on
      -ot per_layer_token_embd=CPU
      --n-cpu-moe 25
      --no-mmproj
      -c 131072 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0

  # Reviewer variant: same model, smaller quant, no expert offload. 64K like the incumbent reviewer.
  "gemma-4-26b-a4b-gpu":
    ttl: 600
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q3_K_XL
      --no-mmproj
      -c 65536 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 64

  "qwen3.8-27b-q3":
    ttl: 600
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/Qwen3.8-27B-GGUF:UD-Q3_K_XL
      --no-mmproj
      -c 32768 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 20 --min-p 0.0

  # Fast / docs / vision challenger: keeps its mmproj, 128K like the incumbent.
  "gemma-4-e2b":
    ttl: 600
    cmd: |
      ${server} ${common}
      --port ${PORT}
      -hf unsloth/gemma-4-E2B-it-GGUF:Q8_0
      -c 131072 -np 1
      -ctk q8_0 -ctv q8_0
      --temp 1.0 --top-p 0.95 --top-k 64
```

- `gemma-4-26b-a4b`: UD-Q4_K_XL is 17.0 GB, so some experts must sit in RAM. `--n-cpu-moe 8` is a starting guess; tune it as in setup §7.3.
- `gemma-4-26b-a4b-gpu`: no `--n-cpu-moe`, everything on the GPU. UD-Q3_K_XL is 12.9 GB, which leaves about 1.5 GB for KV cache and compute buffers. If peak VRAM goes over ~14.5 GB, switch to `UD-IQ3_XXS` (11.4 GB) or `-c 32768`.
- `qwen4-35b-a3b-gsq`: the repo holds only file 1 of 2 for each build. File 2, the n-gram table, is stored once in `ngram/` and serves every build, so `-hf` can't fetch a working model. Download by hand, then load with `-m` and `--ple` (an alias of `--shard`, present in this llama.cpp build):
    ```bash
    uvx --from huggingface_hub hf download ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF \
      --include "*Q4_K_S*.gguf" "ngram/*BF16*" --local-dir ~/Projects/llm-workspace/models/gsq
    ```
    - ISTA measured everything with the BF16 table (41.0 GB). The Q8_0 table (21.8 GB) saves disk; ISTA says it changes neither VRAM nor speed, but they haven't benchmarked its quality.
    - Q4_K_S is the 4-bit A/B against UD-Q4_K_XL. ISTA recommends Q3_K (16.6 GB) and reports no meaningful difference from Q4_K_S, so it's worth a second run if the planner budget allows.
    - Prefetch line (no download, validation only): `"qwen4-35b-a3b-gsq|-m $HOME/Projects/llm-workspace/models/gsq/Qwen4-35B-A3B-GSQ-RCO-Q4_K_S-00001-of-00002.gguf --ple $HOME/Projects/llm-workspace/models/gsq/ngram/Qwen4-35B-A3B-ngram-BF16.gguf --load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --n-cpu-moe 25 --no-mmproj -fa on -ctk q8_0 -ctv q8_0"`.
    - Effort mapping: add `EFFORT_KWARGS["qwen4-35b-a3b-gsq"] = EFFORT_KWARGS["qwen4-35b-a3b"]` in both `server.py` and `run.py`.
- `qwen3.8-27b-q3`: should fit fully on the GPU. It is the analyst challenger against the Qwen4 incumbent.
- `gemma-4-e2b`: vision stays on, because the fast role takes screenshots. `-hf` also fetches the 1.0 GB mmproj.
- **Reasoning effort for Gemma:** the bridge sends no reasoning kwargs to Gemma models, so they run with their template default. If you want Gemma tested with thinking on/off, check its template's flag first.
- **Add the new ids to the bridge's `EFFORT_KWARGS`:** for each challenger, copy the entry of its family (Qwen4 ids → `qwen4-35b-a3b`). The bridge no longer has a Qwen3.8 entry: copy the `qwen3.8-27b` mapping from `run.py` into `server.py` for `qwen3.8-27b-q3`. Without an entry, effort settings won't reach the model.

> **Implemented harness:** the running version of this phase lives in `bench/`: `bench.py` drives pull → up → fit → speed → run → report → prune per category, `models.yaml` is the single manifest, and `sandbox.py` replaces Docker (bwrap + systemd-run, no daemon, no docker group). Results and decisions go to `docs/benchmark.md`. Order: planner, coder, analyst, reviewer, ui, fast, extraction. Planner, analyst and reviewer gain Swift-Qwen4, Ternary Bonsai and the Inkling GSQ-RCO A/B listed above. The sections below are the original design; where they differ, `bench/` wins.

## 1.2 Task sets

Tasks are YAML, one file per role. Write them from real work: your projects make better test material than generic puzzles. Aim for 15–25 per role. Mix easy and hard, and include 3–5 tasks where you already know the right answer.

Every task has a **rubric**: a checklist of things a good answer must contain or get right. For reviewer tasks, plant defects in a fixture file and list them as the rubric. That makes reviewer scoring close to objective (recall of planted defects).

Layout:

```
~/Projects/llm-workspace/bench/
├── pyproject.toml
├── run.py            # runs tasks × models × repeats → raw.jsonl + blind judge packs
├── speed.py          # prompt/gen tok/s at 1K / 16K / 64K context
├── report.py         # joins blind scores with the key → markdown report
├── tasks/
│   ├── planner.yaml
│   ├── analyst.yaml
│   ├── reviewer.yaml
│   └── fast.yaml
├── fixtures/         # files referenced by tasks (designs with planted bugs, docs to summarise…)
└── results/<run_id>/ # outputs, judge packs, key, scores, report
```

`tasks/reviewer.yaml` (format example: one task with planted defects, one rubric task):

```yaml
role: reviewer
tasks:
  - id: rev-01-wal
    effort: high
    max_tokens: 16384
    files: [fixtures/wal-design.md]
    prompt: |
      Review the storage design in the attached file as a senior systems engineer.
      List every correctness, durability and concurrency defect you find.
      For each: location, why it is wrong, concrete fix. No praise, no summary.
    rubric:
      - "Writes are acknowledged before fsync of the log (durability loss on crash)"
      - "Checkpoint truncates the log without waiting for in-flight transactions"
      - "Recovery replays records without checking the CRC, so torn writes get applied"
      - "Log sequence number is a 32-bit counter that wraps"
      - "Two writer threads append without a lock around the buffer offset"

  - id: rev-02-wayland-ipc
    effort: high
    max_tokens: 16384
    files: [fixtures/escapement-ipc.md]
    prompt: |
      Critique this IPC design for a Rust Wayland shell (bar, launcher, notifications).
      Focus on failure modes, back-pressure and versioning. Be specific.
    rubric:
      - "Identifies unbounded queue / missing back-pressure between daemon and clients"
      - "Notes there is no protocol version negotiation"
      - "Flags behaviour when the compositor restarts or the socket disappears"
      - "Proposes a concrete fix for each issue, not just the problem"
      - "No invented APIs or Wayland protocols"
```

The same format covers the other roles: planner tasks give a design brief and get rubric items on architecture choices, analyst tasks get a deep-dive question on one module, and fast tasks get a summary or doc draft with rubric items on coverage and accuracy.

### Coder tasks: graded by tests, then by rubric

Coder tasks carry a `check` block. The harness takes the **last fenced code block** of the answer and writes it into a copy of a fixture project. It then runs the test command inside a Docker container with no network, a CPU and memory cap and a timeout, because the code comes from a model. Pass/fail and the output tail go into the judge pack, so Claude sees the test result while scoring the rubric (readability, idiom, edge-case handling).

Fixture projects live in `fixtures/coder/<name>/`. Each one is a minimal project with the tests already written and the target file missing or stubbed. Mix in work from your own projects (Rust for Escapement, Kotlin for Diptych, C for the OS/kernel track, Python for the ML work), so that the winner is the model that's good in *your* languages.

`tasks/coder.yaml`:

```yaml
role: coder
tasks:
  - id: code-01-rust-ringbuf
    effort: high
    max_tokens: 24576
    files: [fixtures/coder/ringbuf/src/lib.rs, fixtures/coder/ringbuf/tests/ring.rs]
    prompt: |
      Implement the lock-free single-producer/single-consumer ring buffer whose API is stubbed in src/lib.rs,
      so that tests/ring.rs passes. Use only std. Return the COMPLETE src/lib.rs in one ```rust code block.
    check:
      fixture: fixtures/coder/ringbuf
      file: src/lib.rs
      image: rust:1
      cmd: cargo test --offline -q 2>&1
      timeout: 600
    rubric:
      - "Correct Acquire/Release ordering on head/tail (no SeqCst everywhere, no Relaxed where it matters)"
      - "Capacity handling is correct (power-of-two mask or explicit full/empty distinction)"
      - "No unsafe beyond what is needed; each unsafe block has a SAFETY comment"
      - "Drop releases remaining elements"

  - id: code-02-c-slab
    effort: high
    max_tokens: 24576
    files: [fixtures/coder/slab/slab.h, fixtures/coder/slab/test_slab.c]
    prompt: |
      Implement slab.c for the fixed-size object allocator declared in slab.h so that test_slab.c passes
      under -fsanitize=address,undefined. Return the COMPLETE slab.c in one ```c code block.
    check:
      fixture: fixtures/coder/slab
      file: slab.c
      image: gcc:14
      cmd: gcc -std=c11 -Wall -Wextra -Werror -fsanitize=address,undefined -o t test_slab.c slab.c && ./t
    rubric:
      - "Free list threaded through free objects, O(1) alloc/free"
      - "Alignment of returned objects respected"
      - "Double free / foreign pointer detected or documented"
      - "No leaks on slab destroy"

  - id: code-03-kotlin-parser
    effort: medium
    max_tokens: 16384
    files: [fixtures/coder/romheader/src/main/kotlin/RomHeader.kt, fixtures/coder/romheader/src/test/kotlin/RomHeaderTest.kt]
    prompt: |
      Implement RomHeader.parse() for Game Boy cartridge headers (title, CGB flag, cartridge type,
      ROM/RAM size, header checksum validation) so the tests pass. Return the COMPLETE RomHeader.kt in one ```kotlin code block.
    check:
      fixture: fixtures/coder/romheader
      file: src/main/kotlin/RomHeader.kt
      image: gradle:jdk21
      cmd: gradle test --offline -q
      timeout: 900
    rubric:
      - "Header checksum computed over 0x0134..0x014C as specified"
      - "Unknown cartridge types handled without crashing"
      - "No allocation-heavy byte copying in the hot path"
```

- **Pre-fetch dependencies into the fixture.** The sandbox has no network, so `--offline` builds fail unless dependencies are already there: vendor them (`cargo vendor`, a populated Gradle cache) or keep fixtures dependency-free. Dependency-free fixtures are the simpler option.
- **Pull the images once:** `docker pull rust:1 gcc:14 gradle:jdk21 python:3.13-slim`.
- **Aim for 15–20 coder tasks** across your languages, a third of them with known-tricky edge cases.

## 1.3 Harness

```bash
mkdir -p ~/Projects/llm-workspace/bench/{tasks,fixtures,results}
cd ~/Projects/llm-workspace/bench
uv init --bare --python 3.13
uv add httpx pyyaml
```

### `run.py`

```python
"""Run benchmark tasks against llama-swap models; write raw results and blind judge packs.

Usage:
  uv run run.py --role reviewer --models gpt-oss-20b,gemma-4-26b-a4b-gpu --repeats 2
Models run in the outer loop so each model is swapped in once.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import string
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

import httpx
import yaml

BASE_URL = "http://127.0.0.1:8080"
HEADERS = {"Authorization": f"Bearer {os.environ['LLAMA_SWAP_API_KEY']}"}   # llama-swap apiKeys
ROOT = Path(__file__).resolve().parent

# Same effort mapping as the MCP bridge (keep in sync).
EFFORT_KWARGS = {
    "qwen4-35b-a3b": {"off": {"reasoning_effort": "off"}, "low": {"reasoning_effort": "low"},
                      "medium": {"reasoning_effort": "high"}, "high": {"reasoning_effort": "high"},
                      "max": {"reasoning_effort": "xhigh"}},
    "qwen3.8-27b": {"off": {"enable_thinking": False}, "low": {"reasoning_effort": "low"},
                    "medium": {"reasoning_effort": "medium"}, "high": {"reasoning_effort": "xhigh"},
                    "max": {"reasoning_effort": "xhigh"}},
    "gpt-oss-20b": {"off": {"reasoning_effort": "low"}, "low": {"reasoning_effort": "low"},
                    "medium": {"reasoning_effort": "medium"}, "high": {"reasoning_effort": "high"},
                    "max": {"reasoning_effort": "high"}},
}
EFFORT_KWARGS["qwen3.8-27b-q3"] = EFFORT_KWARGS["qwen3.8-27b"]
EFFORT_KWARGS["qwen4-35b-a3b-gsq"] = EFFORT_KWARGS["qwen4-35b-a3b"]


def load_tasks(role: str) -> list[dict]:
    data = yaml.safe_load((ROOT / "tasks" / f"{role}.yaml").read_text())
    return data["tasks"]


def build_prompt(task: dict) -> str:
    parts = []
    for f in task.get("files", []):
        p = ROOT / f
        parts.append(f'<file path="{f}">\n{p.read_text(encoding="utf-8")}\n</file>')
    parts.append(task["prompt"])
    return "\n\n".join(parts)


def call(client: httpx.Client, model: str, task: dict) -> dict:
    effort = task.get("effort", "medium")
    body = {
        "model": model,
        "messages": [{"role": "user", "content": build_prompt(task)}],
        "max_tokens": task.get("max_tokens", 16384),
    }
    kwargs = EFFORT_KWARGS.get(model, {}).get(effort)
    if kwargs:
        body["chat_template_kwargs"] = kwargs
    t0 = time.monotonic()
    r = client.post("/v1/chat/completions", json=body)
    wall = time.monotonic() - t0
    if r.status_code != 200:
        return {"error": f"HTTP {r.status_code}: {r.text[:500]}", "wall_s": wall}
    d = r.json()
    msg, choice = d["choices"][0]["message"], d["choices"][0]
    return {
        "answer": msg.get("content") or "",
        "reasoning_chars": len(msg.get("reasoning_content") or ""),
        "finish": choice.get("finish_reason"),
        "usage": d.get("usage", {}),
        "prompt_tok_s": d.get("timings", {}).get("prompt_per_second"),
        "gen_tok_s": d.get("timings", {}).get("predicted_per_second"),
        "wall_s": wall,
    }


FENCE = re.compile(r"```[\w+.-]*\n(.*?)```", re.S)


def run_check(task: dict, answer: str) -> dict:
    """Coder tasks: drop the answer's last code block into a copy of the fixture project,
    then run the test command in a network-less Docker container. Returns pass/fail + output tail."""
    chk = task["check"]
    blocks = FENCE.findall(answer or "")
    if not blocks:
        return {"passed": False, "check_output": "no code block in answer"}
    with tempfile.TemporaryDirectory(prefix="bench-") as tmp:
        work = Path(tmp) / "w"
        shutil.copytree(ROOT / chk["fixture"], work)
        (work / chk["file"]).parent.mkdir(parents=True, exist_ok=True)
        (work / chk["file"]).write_text(blocks[-1])
        cmd = ["docker", "run", "--rm", "--network", "none", "--cpus", "4", "--memory", "4g",
               "-v", f"{work}:/w", "-w", "/w", chk["image"], "sh", "-c", chk["cmd"]]
        try:
            p = subprocess.run(cmd, capture_output=True, text=True, timeout=chk.get("timeout", 300))
            return {"passed": p.returncode == 0, "check_output": (p.stdout + p.stderr)[-1500:]}
        except subprocess.TimeoutExpired:
            return {"passed": False, "check_output": "timeout"}


def label(i: int) -> str:
    return string.ascii_uppercase[i] if i < 26 else f"Z{i}"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--role", required=True)
    ap.add_argument("--models", required=True, help="comma-separated llama-swap ids")
    ap.add_argument("--repeats", type=int, default=2)
    ap.add_argument("--only", default="", help="comma-separated task ids")
    args = ap.parse_args()

    models = [m.strip() for m in args.models.split(",") if m.strip()]
    tasks = load_tasks(args.role)
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]

    run_id = f"{datetime.now():%Y%m%d-%H%M}-{args.role}"
    out = ROOT / "results" / run_id
    (out / "judge").mkdir(parents=True)
    raw_path = out / "raw.jsonl"

    timeout = httpx.Timeout(connect=10, read=None, write=60, pool=10)
    with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=timeout) as client, raw_path.open("a") as raw:
        for model in models:                                   # outer loop = one swap per model
            for task in tasks:
                for rep in range(args.repeats):
                    print(f"{model} {task['id']} #{rep}", flush=True)
                    res = call(client, model, task)
                    if "check" in task and "answer" in res:
                        res |= run_check(task, res["answer"])
                    rec = {"model": model, "task_id": task["id"], "repeat": rep, **res}
                    raw.write(json.dumps(rec) + "\n")
                    raw.flush()

    # Blind judge packs: per task, all (model, repeat) answers shuffled under letter labels.
    records = [json.loads(line) for line in raw_path.read_text().splitlines()]
    key: dict[str, dict[str, dict]] = {}
    rng = random.Random()
    for task in tasks:
        recs = [r for r in records if r["task_id"] == task["id"]]
        rng.shuffle(recs)
        key[task["id"]] = {}
        lines = [f"# Task {task['id']}", "", "## Prompt", "", task["prompt"].strip(), ""]
        if task.get("files"):
            lines += ["Files given to the model: " + ", ".join(task["files"]), ""]
        lines += ["## Rubric (score each item 0 = missing/wrong, 1 = partial, 2 = fully correct)", ""]
        lines += [f"{i + 1}. {item}" for i, item in enumerate(task["rubric"])]
        lines += ["", "## Answers", ""]
        for i, r in enumerate(recs):
            lab = label(i)
            key[task["id"]][lab] = {"model": r["model"], "repeat": r["repeat"]}
            body = r.get("answer") or f"(no answer: {r.get('error') or 'empty'})"
            lines += [f"### Answer {lab}", ""]
            if "passed" in r:
                lines += [f"Automated tests: {'PASS' if r['passed'] else 'FAIL'}", "", "```", r.get("check_output", ""), "```", ""]
            lines += [body.strip(), ""]
        (out / "judge" / f"{task['id']}.md").write_text("\n".join(lines))

    (out / "key.json").write_text(json.dumps(key, indent=2))
    meta = {"role": args.role, "models": models, "repeats": args.repeats,
            "tasks": [t["id"] for t in tasks], "rubric_sizes": {t["id"]: len(t["rubric"]) for t in tasks}}
    (out / "meta.json").write_text(json.dumps(meta, indent=2))
    print(f"\nDone → {out}\nNext: judge the packs in {out / 'judge'} (Claude Code skill bench-judge), then report.py")


if __name__ == "__main__":
    main()
```

### `speed.py`

```python
"""Measure prompt-processing and generation speed per model at several context depths.

Usage: uv run speed.py --models qwen4-35b-a3b,qwen3.8-27b-q3 --depths 1000,16000,64000
Uses filler text from the llama.cpp sources; ~4 chars per token is assumed for sizing.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx

BASE_URL = "http://127.0.0.1:8080"
HEADERS = {"Authorization": f"Bearer {os.environ['LLAMA_SWAP_API_KEY']}"}   # llama-swap apiKeys
FILLER_SRC = Path.home() / "Projects/llm-workspace/src/llama.cpp/src"


def filler(chars: int) -> str:
    text = "".join(p.read_text(errors="replace") for p in sorted(FILLER_SRC.glob("*.cpp")))
    while len(text) < chars:
        text += text
    return text[:chars]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--models", required=True)
    ap.add_argument("--depths", default="1000,16000,64000")
    ap.add_argument("--gen", type=int, default=256)
    args = ap.parse_args()

    timeout = httpx.Timeout(connect=10, read=None, write=120, pool=10)
    rows = []
    with httpx.Client(base_url=BASE_URL, headers=HEADERS, timeout=timeout) as c:
        for model in args.models.split(","):
            # warm-up: triggers the swap so the first depth isn't charged with load time
            c.post("/v1/chat/completions", json={"model": model, "max_tokens": 8,
                                                 "messages": [{"role": "user", "content": "hi"}]})
            for depth in map(int, args.depths.split(",")):
                body = {
                    "model": model,
                    "max_tokens": args.gen,
                    "cache_prompt": False,
                    "messages": [{"role": "user",
                                  "content": "Continue this code with a plausible next function.\n\n" + filler(depth * 4)}],
                }
                r = c.post("/v1/chat/completions", json=body)
                if r.status_code != 200:
                    rows.append({"model": model, "depth": depth, "error": r.text[:200]})
                    continue
                d = r.json()
                t = d.get("timings", {})
                rows.append({"model": model, "depth": d.get("usage", {}).get("prompt_tokens", depth),
                             "prompt_tok_s": round(t.get("prompt_per_second", 0)),
                             "gen_tok_s": round(t.get("predicted_per_second", 0), 1)})
                print(json.dumps(rows[-1]), flush=True)

    print("\n| Model | Prompt tokens | Prompt tok/s | Gen tok/s |\n| --- | --- | --- | --- |")
    for r in rows:
        if "error" in r:
            print(f"| {r['model']} | {r['depth']} | error | {r['error'][:40]} |")
        else:
            print(f"| {r['model']} | {r['depth']} | {r['prompt_tok_s']} | {r['gen_tok_s']} |")


if __name__ == "__main__":
    main()
```

Contexts above a model's `-c` (e.g. 64K on a 32K model) fail by design. That failure counts as a result: it tells you the configured ceiling. Run `nvidia-smi` alongside and record the peak VRAM per model.

### `report.py`

```python
"""Join blind scores with the key and print a per-model report for one run.

scores.jsonl lines (written by the judge): {"task_id": "...", "label": "A", "items": [2,1,0,2,2], "notes": "..."}
Usage: uv run report.py results/<run_id>
"""

from __future__ import annotations

import json
import statistics as st
import sys
from collections import defaultdict
from pathlib import Path


def main() -> None:
    run = Path(sys.argv[1])
    key = json.loads((run / "key.json").read_text())
    meta = json.loads((run / "meta.json").read_text())
    raw = [json.loads(line) for line in (run / "raw.jsonl").read_text().splitlines()]
    scores = [json.loads(line) for line in (run / "scores.jsonl").read_text().splitlines() if line.strip()]

    quality: dict[str, list[float]] = defaultdict(list)
    per_task: dict[tuple[str, str], list[float]] = defaultdict(list)
    for s in scores:
        who = key[s["task_id"]][s["label"]]
        max_pts = 2 * meta["rubric_sizes"][s["task_id"]]
        pct = 100 * sum(s["items"]) / max_pts
        quality[who["model"]].append(pct)
        per_task[(who["model"], s["task_id"])].append(pct)

    lines = [f"# Benchmark report — {meta['role']} ({run.name})", "",
             "| Model | Quality % (mean) | Quality % (worst task) | Tests passed | Median wall s | Median gen tok/s | Truncated/empty/errors |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    for model in meta["models"]:
        recs = [r for r in raw if r["model"] == model]
        q = quality.get(model, [])
        task_means = [st.mean(v) for (m, _), v in per_task.items() if m == model]
        walls = [r["wall_s"] for r in recs if "wall_s" in r]
        gens = [r["gen_tok_s"] for r in recs if r.get("gen_tok_s")]
        checked = [r for r in recs if "passed" in r]
        tests = f"{sum(r['passed'] for r in checked)}/{len(checked)}" if checked else "—"
        bad = sum(1 for r in recs if r.get("error") or r.get("finish") == "length" or not (r.get("answer") or "").strip())
        lines.append(
            f"| {model} | {st.mean(q):.1f} | {min(task_means):.1f} | {tests} | {st.median(walls):.0f} | "
            f"{st.median(gens):.1f} | {bad}/{len(recs)} |" if q and walls and gens else f"| {model} | — | — | {tests} | — | — | {bad}/{len(recs)} |"
        )

    lines += ["", "## Per task (mean quality %)", "", "| Task | " + " | ".join(meta["models"]) + " |",
              "| --- |" + " --- |" * len(meta["models"])]
    for t in meta["tasks"]:
        cells = [f"{st.mean(per_task[(m, t)]):.0f}" if per_task.get((m, t)) else "—" for m in meta["models"]]
        lines.append(f"| {t} | " + " | ".join(cells) + " |")

    report = "\n".join(lines)
    (run / "report.md").write_text(report)
    print(report)


if __name__ == "__main__":
    main()
```

## 1.4 Blind judging in Claude Code (D1)

Claude judges each pack without knowing which model wrote which answer, and writes item scores to `scores.jsonl`. The skill keeps every judging pass consistent.

`~/.claude/skills/bench-judge/SKILL.md`

```markdown
---
name: bench-judge
description: Blind-score local-model benchmark answers against a rubric. Use when asked to judge a benchmark run in ~/Projects/llm-workspace/bench/results/<run_id>.
---

# Blind benchmark judging

Input: a run directory `~/Projects/llm-workspace/bench/results/<run_id>/` with `judge/*.md` packs.
Output: `scores.jsonl` in the run directory, one JSON object per answer.

Rules:
1. Do NOT open `key.json` or `raw.jsonl`. Judge only from the pack files.
2. For each pack, read the prompt, any referenced fixture under ~/Projects/llm-workspace/bench/fixtures/, and the rubric.
3. Score every answer on every rubric item: 0 = missing or wrong, 1 = partial or vague, 2 = fully correct and specific.
4. Penalise invented facts: if an answer asserts a defect/fact that is false, note it in `notes` and cap that item at 0.
5. Do not reward length or style. A short answer that hits every item beats a long one that hits fewer.
6. Score answers independently; don't let one answer's content change another's score.
7. Append one line per answer to scores.jsonl:
   {"task_id": "<id>", "label": "<letter>", "items": [<int per rubric item>], "notes": "<≤30 words>"}
8. After all packs: run `cd ~/Projects/llm-workspace/bench && uv run report.py results/<run_id>` and show the report.
```

Runs whose answers hit the 60K tool-output limit, or that span many packs, can be judged in batches: "judge packs rev-01 to rev-05".

## 1.5 Procedure

```bash
cd ~/Projects/llm-workspace/bench
# planner: add the ids you gave Inkling-2-Mini and Ornith 1.5 to both lists
uv run speed.py --models qwen4-35b-a3b,qwen4-35b-a3b-gsq,gemma-4-26b-a4b --depths 1000,16000,32000
uv run run.py --role planner --models qwen4-35b-a3b,qwen4-35b-a3b-gsq,gemma-4-26b-a4b --repeats 2
# in Claude Code:  "Use the bench-judge skill on results/<run_id>"
# repeat run.py + judging for analyst, reviewer, fast
```

Budget: the planner role, 20 tasks × 5 models × 2 repeats, is 200 generations. At a few minutes each for the slow models, run it overnight and judge the next day.

## 1.6 Decision rule

For each role:

1. Drop any model with more than 10% truncated/empty/error answers at its configured `max_tokens`.
2. Set a time budget per call: planner ≤ 5 min, analyst ≤ 5 min, reviewer ≤ 3 min, fast ≤ 45 s (adjust these to your patience).
3. Among the models inside the budget, pick the highest mean quality.
4. If two models are within 3 points, take the faster one. Also look at "worst task": a model that collapses on one task type is riskier than the mean suggests.
5. Coder only: rank by **tests passed** first and rubric quality second. A model that writes nicer code but fails tests loses.
6. Reviewer only: also compare which planted defects each model found. If two reviewers catch *different* defects, keep both and use `ask_panel`.

Then update three places so they agree:

- `ROLES` in the bridge's `server.py` (add `"coder": "<winner id>"`)
- the aliases in `config.yaml`
- the role table in `~/.claude/CLAUDE.md`. Add a coder row: `| coder | <winner> | Implementing well-specified functions/modules with tests; Claude reviews the diff before applying |`

The coder model also needs an `EFFORT_KWARGS` entry in both `server.py` and `run.py` if it belongs to a family that isn't mapped yet. Check its model card for how it switches reasoning on and off.

Keep each run's `report.md`. Re-run the benchmark whenever a new model or quant comes out; the harness is meant to be reused.

---

# Phase 2 — Agentic workflow (D2)

**Recommended design:** Claude Code is the orchestrator. Local models are workers reached through MCP tools. Workflows are written as Claude Code **skills**, so they're versioned text files you can read and edit rather than framework code. RAG (phase 3) and graph memory (phase 4) plug in as further MCP servers that both Claude and local agents can reach.

```
                 ┌──────────────── Claude Code (orchestrator) ────────────────┐
                 │  skills: design-review · research-synthesis · doc-draft    │
                 └───────┬──────────────────┬───────────────────┬─────────────┘
                         │ MCP stdio        │ MCP (http)        │ MCP (http)
                 local-llm bridge     local-rag (phase 3)   graphiti (phase 4)
                         │                  │                   │
                   llama-swap :8080 ◄───────┴── embed/rerank ───┘
                   (one chat model at a time + always-on CPU embedder/reranker)
```

Why not a framework-first agent loop now: with one GPU and one chat model loaded at a time, the expensive part is swaps, not orchestration logic. Claude can see the whole task and batch calls per model; a fixed graph can't. A fully-local runner (LangGraph) is worth adding later, for unattended runs when Claude isn't in the loop. That is the D2 alternative, and its design is in §2.4.

## 2.1 Workflow patterns

| Pattern | Flow | Models |
| --- | --- | --- |
| Design review | Claude drafts → panel critiques → Claude reconciles | reviewer + analyst, effort high |
| Divergent planning | planner proposes 2–3 architectures → reviewer attacks each → Claude picks and justifies | planner (max) → reviewer |
| Research synthesis | RAG search → fast summarises each source → analyst synthesises → Claude verifies citations | fast → analyst |
| Doc draft | Claude outlines → fast drafts sections from RAG hits → Claude edits | fast |
| Memory write-back | At the end of a task, Claude writes decisions/constraints to graph memory | (phase 4) |

Swap discipline, the core scheduling rule: **group all calls for one model together**. Within a workflow, order the steps by model, e.g. run all `fast` summaries before any `analyst` call. A swap costs anywhere from seconds (Gemma) to minutes (Qwen4 with a cold page cache).

## 2.2 Skills

`~/.claude/skills/design-review/SKILL.md`

```markdown
---
name: design-review
description: Multi-model review of a design, plan or architecture doc using local models (reviewer + analyst) with Claude reconciling. Use when asked to review/critique a design or plan.
---

# Design review with local models

1. Make sure the design exists as a file; if it only exists in chat, write it to a temp .md file first. Use its ABSOLUTE path.
2. `local_status` — note which model is loaded; if `analyst` is loaded, put it first in the panel to save a swap.
3. `ask_panel(models=[...reviewer, analyst in the cheapest order...], files=[path], effort="high", system=...)`
   System prompt: "You are a senior systems engineer reviewing a design. List concrete defects (correctness,
   failure modes, scalability, security, maintainability). For each: location, why, fix. No praise."
4. If phase 3 is set up and the design references existing code, run `rag_search` for the 2-3 most relevant
   components first and include those file paths in `files`.
5. Reconcile: produce a table — Issue | Raised by | Verdict (accept/reject/needs-info) | Reason | Change to make.
   Check every accepted issue against the actual design text; reject anything the design already handles.
6. Apply accepted changes to the design file only if the user asked for edits; otherwise propose them.
7. If phase 4 is set up: write the final decisions (not the debate) to graph memory under the project's group.
```

`~/.claude/skills/research-synthesis/SKILL.md`

```markdown
---
name: research-synthesis
description: Answer a question from the user's own indexed files using local RAG + local models, with Claude verifying every citation. Use for questions about the user's repos/notes/docs.
---

# Research synthesis

1. `rag_search(query, k=8)` — reformulate the query 1-2 times if the first hits are weak; collect distinct sources.
2. Batch on `fast`: for each source file worth reading in full, `ask_local(model="fast", effort="low",
   files=[path], prompt="Extract every fact relevant to: <question>. Quote file:line where possible.")`
3. One `analyst` call: give it the question plus the extracted notes (as a temp file) and ask for a synthesis
   with explicit uncertainty.
4. Verify: open the cited files/lines yourself for every claim that matters; drop or fix anything unsupported.
5. Answer with file paths as sources. Say which parts came from local models.
```

`~/.claude/skills/doc-draft/SKILL.md`

```markdown
---
name: doc-draft
description: Draft a Markdown document with local models doing first drafts and Claude editing. Use when the user asks for a doc and local drafting is appropriate.
---

# Doc draft (output is always a Markdown file)

1. Claude writes the outline (headings + 1-line intent each) to <name>.md.
2. For sections that summarise existing material: `rag_search` per section, then batch `ask_local(model="fast",
   effort="low", files=[hits...], prompt="Draft section '<heading>' in plain technical prose, <words> words")`.
3. Claude rewrites each draft section: fix facts against sources, cut filler, match the user's blunt technical tone.
4. Deliver the .md file.
```

## 2.3 Hooks (optional)

Claude Code hooks can enforce rules without having to rely on the model remembering them. A useful one for this stack: a `PreToolUse` hook on `ask_local`/`ask_panel` that refuses relative paths in `files`. Add hooks once the skills have stabilised; check the current hook schema in the Claude Code docs at that point.

## 2.4 Fully-local runner (D2 alternative, deferred)

If you choose "both" in D2, the local runner would look like this:

- **Shape:** a LangGraph (Python, uv) graph — planner node → reviewer node → revise loop (max N) → writer node, with an explicit model order so it swaps at most once per stage.
- **Tools:** it reuses the same RAG and Graphiti MCP servers over HTTP, so memory is shared with Claude.
- **Use:** unattended jobs, e.g. nightly indexing summaries, or drafting from a queue of briefs.
- **Not built until confirmed:** it adds a framework dependency and a second orchestration path to maintain.

---

# Phase 3 — RAG

**Goal:** Claude and the local models get one shared search over your repos and notes. It uses hybrid retrieval (dense embeddings + BM25 sparse), fused with RRF and reranked by a cross-encoder.

Components:

| Component | Choice | Runs on | Memory |
| --- | --- | --- | --- |
| Vector store | Qdrant (Docker) | CPU | ~0.5–1 GB RAM for a personal corpus |
| Embedder | Qwen3-Embedding-0.6B Q8_0 via llama-server `--embedding` | CPU only | ~0.7 GB RAM |
| Reranker | Qwen3-Reranker-0.6B Q8_0 via llama-server `--reranking` | CPU only | ~0.7 GB RAM |
| Sparse (BM25) | fastembed `Qdrant/bm25` inside the RAG server | CPU | small |
| Interface | `local-rag` MCP server (stdio for Claude Code, HTTP for local agents) | CPU | small |

Embedder and reranker run **CPU-only** (`--device none`), so they never take VRAM from the chat models. 0.6B models on a 9700X are fast enough for personal-scale indexing and for queries. If indexing a large repo turns out too slow, that is the point to revisit D5.

## 3.1 Docker + services (D3)

```bash
sudo pacman -S --needed docker docker-compose
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"     # log out/in afterwards
mkdir -p ~/Projects/llm-workspace/services/{qdrant,falkordb}
```

`~/Projects/llm-workspace/services/compose.yaml` (FalkorDB is phase 4; it's harmless to start it now):

```yaml
services:
  qdrant:
    image: qdrant/qdrant:latest
    restart: unless-stopped
    ports:
      - "127.0.0.1:6333:6333"   # REST + dashboard at /dashboard
      - "127.0.0.1:6334:6334"   # gRPC
    volumes:
      - ./qdrant:/qdrant/storage

  falkordb:
    image: falkordb/falkordb:latest
    restart: unless-stopped
    ports:
      - "127.0.0.1:6379:6379"   # Redis protocol (Graphiti connects here)
      - "127.0.0.1:3000:3000"   # FalkorDB browser UI
    volumes:
      - ./falkordb:/var/lib/falkordb/data   # data path from the FalkorDB README
```

```bash
cd ~/Projects/llm-workspace/services && docker compose up -d
curl -s localhost:6333/healthz
```

Ports bind to `127.0.0.1` only. Neither database has auth configured, so they must not be reachable from the LAN.

## 3.2 Embedder + reranker in llama-swap

Append to `config.yaml`. The `groups` block makes both always-on and keeps them out of the chat-model swapping:

```yaml
  # ---- Retrieval (CPU only, always on) ----
  "embed":
    name: "Qwen3-Embedding 0.6B (CPU)"
    cmd: |
      ${server} --host 127.0.0.1 --offline --port ${PORT}
      -hf Qwen/Qwen3-Embedding-0.6B-GGUF:Q8_0
      --embedding --pooling last
      --device none --threads 4
      -c 8192 -b 8192 -ub 8192

  "rerank":
    name: "Qwen3-Reranker 0.6B (CPU)"
    cmd: |
      ${server} --host 127.0.0.1 --offline --port ${PORT}
      -hf ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF
      --reranking
      --device none --threads 4
      -c 8192 -b 8192 -ub 8192

groups:
  "retrieval":
    persistent: true     # chat-model swaps never unload these
    swap: false          # both members stay loaded together
    exclusive: false     # loading them never unloads the chat model
    members: ["embed", "rerank"]
```

- `--pooling last`: Qwen3-Embedding uses last-token pooling.
- `--device none`: no GPU at all, so the chat model keeps every MB of VRAM.
- `-ub 8192`: for embeddings and reranking, each input must fit in one micro-batch.
- **Repos:** `Qwen/Qwen3-Embedding-0.6B-GGUF` (Q8_0, 0.64 GB) and `ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF` (0.64 GB) both exist. The fallback is a bge-reranker-v2-m3 GGUF.
- **Threads:** 4 of 8 cores. Queries are tiny. Bulk indexing while Qwen4 is generating will slow both, because they share the cores: index when the GPU model is idle, or lower to `--threads 2`.
- **`groups:` sits at top level,** not inside `models:`.

Prefetch both by adding them to `prefetch.sh`. Use these entries, which have no `--spec`/`-fa` flags; the test prompt will fail for embedding models, so only check that the server comes up:

```bash
  "embed|-hf Qwen/Qwen3-Embedding-0.6B-GGUF:Q8_0 --embedding --pooling last --device none"
  "rerank|-hf ggml-org/Qwen3-Reranker-0.6B-Q8_0-GGUF --reranking --device none"
```

Check the endpoints through llama-swap. It proxies `/v1/rerank`, `/v1/reranking` and `/rerank`; `LLAMA_SWAP_API_KEY` must be exported (setup §7.1):

```bash
curl -s localhost:8080/v1/embeddings -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"embed","input":["hello world"]}' | jq '.data[0].embedding | length'      # → 1024

curl -s localhost:8080/v1/rerank -H "Authorization: Bearer $LLAMA_SWAP_API_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"rerank","query":"what is a WAL","documents":["a write-ahead log records changes before applying them","bananas are yellow"],"top_n":2}' | jq
```

## 3.3 `local-rag` MCP server

```bash
mkdir -p ~/Projects/llm-workspace/rag && cd ~/Projects/llm-workspace/rag
uv init --bare --python 3.13
uv add "mcp[cli]" httpx qdrant-client fastembed
```

`~/Projects/llm-workspace/rag/server.py`

```python
"""local-rag MCP server: hybrid (dense + BM25) search over local files, reranked, backed by Qdrant.

stdio (Claude Code):   uv --directory ~/Projects/llm-workspace/rag run server.py
HTTP (local agents):   uv --directory ~/Projects/llm-workspace/rag run server.py --http   → http://127.0.0.1:8100/mcp
"""

from __future__ import annotations

import asyncio
import os
import sys
import uuid
from pathlib import Path

import httpx
from fastembed import SparseTextEmbedding
from mcp.server.fastmcp import FastMCP
from qdrant_client import AsyncQdrantClient, models

SWAP_URL = os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:8080").rstrip("/")
SWAP_KEY = os.environ.get("LLAMA_SWAP_API_KEY", "")                               # llama-swap apiKeys
QDRANT_URL = os.environ.get("QDRANT_URL", "http://127.0.0.1:6333")
RERANK_PATH = os.environ.get("RERANK_PATH", "/v1/rerank")   # or /upstream/rerank/v1/rerank
EMBED_MODEL, RERANK_MODEL = "embed", "rerank"

CHUNK_CHARS = 3000          # ≈ 750 tokens
OVERLAP_PARAS = 1
MAX_FILE_BYTES = 2_000_000
EMBED_BATCH = 32
EXTS = {".md", ".mdx", ".txt", ".rst", ".py", ".rs", ".c", ".h", ".cpp", ".hpp", ".kt", ".java",
        ".ts", ".tsx", ".js", ".json", ".toml", ".yaml", ".yml", ".sh", ".qml", ".nix", ".go"}
SKIP_DIRS = {".git", "node_modules", "target", "build", "dist", ".venv", "__pycache__", ".next", ".cache"}
QUERY_INSTRUCT = "Instruct: Given a question, retrieve passages from the user's files that answer it\nQuery: "
NS = uuid.UUID("6f1c2b52-8c1e-4b0e-9a57-3f2d9c0b7e11")

mcp = FastMCP("local-rag")
qdrant = AsyncQdrantClient(url=QDRANT_URL)
_bm25: SparseTextEmbedding | None = None


def bm25() -> SparseTextEmbedding:
    global _bm25
    if _bm25 is None:
        _bm25 = SparseTextEmbedding("Qdrant/bm25")
    return _bm25


def _http() -> httpx.AsyncClient:
    headers = {"Authorization": f"Bearer {SWAP_KEY}"} if SWAP_KEY else {}
    return httpx.AsyncClient(base_url=SWAP_URL, headers=headers,
                             timeout=httpx.Timeout(connect=10, read=300, write=60, pool=10))


# ---------- chunking ----------

def iter_files(paths: list[str]):
    for raw in paths:
        p = Path(raw).expanduser().resolve()
        if p.is_file():
            if p.suffix.lower() in EXTS and p.stat().st_size <= MAX_FILE_BYTES:
                yield p
        elif p.is_dir():
            for f in p.rglob("*"):
                if any(part in SKIP_DIRS for part in f.parts):
                    continue
                if f.is_file() and f.suffix.lower() in EXTS and f.stat().st_size <= MAX_FILE_BYTES:
                    yield f


def chunk(text: str, path: Path) -> list[str]:
    """Paragraph-packing chunker; prefixes each chunk with file + nearest Markdown heading."""
    paras = [p for p in text.split("\n\n") if p.strip()]
    chunks, cur, cur_len, heading = [], [], 0, ""
    for para in paras:
        first = para.lstrip().splitlines()[0] if para.strip() else ""
        if first.startswith("#") and path.suffix.lower() in {".md", ".mdx"}:
            heading = first.lstrip("# ").strip()
        if cur and cur_len + len(para) > CHUNK_CHARS:
            chunks.append((heading, "\n\n".join(cur)))
            cur = cur[-OVERLAP_PARAS:] if OVERLAP_PARAS else []
            cur_len = sum(len(c) for c in cur)
        # hard-split giant paragraphs (minified files, long code blocks)
        while len(para) > CHUNK_CHARS:
            chunks.append((heading, para[:CHUNK_CHARS]))
            para = para[CHUNK_CHARS:]
        cur.append(para)
        cur_len += len(para)
    if cur:
        chunks.append((heading, "\n\n".join(cur)))
    return [f"[{path}{' > ' + h if h else ''}]\n{body}" for h, body in chunks]


# ---------- embedding / rerank ----------

async def embed(texts: list[str]) -> list[list[float]]:
    out: list[list[float]] = []
    async with _http() as c:
        for i in range(0, len(texts), EMBED_BATCH):
            r = await c.post("/v1/embeddings", json={"model": EMBED_MODEL, "input": texts[i:i + EMBED_BATCH]})
            r.raise_for_status()
            out += [d["embedding"] for d in sorted(r.json()["data"], key=lambda d: d["index"])]
    return out


def sparse(texts: list[str]) -> list[models.SparseVector]:
    return [models.SparseVector(indices=e.indices.tolist(), values=e.values.tolist()) for e in bm25().embed(texts)]


def sparse_query(text: str) -> models.SparseVector:
    e = next(iter(bm25().query_embed(text)))
    return models.SparseVector(indices=e.indices.tolist(), values=e.values.tolist())


async def rerank(query: str, docs: list[str], top_n: int) -> list[tuple[int, float]]:
    async with _http() as c:
        r = await c.post(RERANK_PATH, json={"model": RERANK_MODEL, "query": query, "documents": docs, "top_n": top_n})
        r.raise_for_status()
        res = r.json()["results"]
    return [(x["index"], x["relevance_score"]) for x in sorted(res, key=lambda x: -x["relevance_score"])][:top_n]


async def ensure_collection(name: str) -> None:
    if await qdrant.collection_exists(name):
        return
    dim = len((await embed(["dimension probe"]))[0])
    await qdrant.create_collection(
        name,
        vectors_config={"dense": models.VectorParams(size=dim, distance=models.Distance.COSINE)},
        sparse_vectors_config={"bm25": models.SparseVectorParams(modifier=models.Modifier.IDF)},
    )
    await qdrant.create_payload_index(name, "path", models.PayloadSchemaType.KEYWORD)


# ---------- tools ----------

@mcp.tool()
async def rag_ingest(paths: list[str], collection: str = "default") -> str:
    """Index files or directories (absolute paths) into a collection. Re-ingesting a file replaces its chunks.
    Skips .git, node_modules, build dirs and files over 2 MB."""
    await ensure_collection(collection)
    files = list(iter_files(paths))
    n_chunks = 0
    for f in files:
        text = f.read_text(encoding="utf-8", errors="replace")
        chunks = chunk(text, f)
        if not chunks:
            continue
        dense = await embed(chunks)
        sp = await asyncio.to_thread(sparse, chunks)
        await qdrant.delete(collection, points_selector=models.FilterSelector(filter=models.Filter(
            must=[models.FieldCondition(key="path", match=models.MatchValue(value=str(f)))])))
        points = [
            models.PointStruct(
                id=str(uuid.uuid5(NS, f"{f}#{i}")),
                vector={"dense": d, "bm25": s},
                payload={"path": str(f), "chunk": i, "text": c, "mtime": f.stat().st_mtime},
            )
            for i, (c, d, s) in enumerate(zip(chunks, dense, sp))
        ]
        await qdrant.upsert(collection, points=points)
        n_chunks += len(points)
    return f"Indexed {len(files)} files, {n_chunks} chunks into '{collection}'."


@mcp.tool()
async def rag_search(query: str, collection: str = "default", k: int = 8, candidates: int = 40) -> str:
    """Hybrid search (dense + BM25, RRF-fused) then cross-encoder rerank. Returns top-k chunks with path and score."""
    if not await qdrant.collection_exists(collection):
        return f"ERROR: collection '{collection}' does not exist (rag_collections lists them)."
    qd = (await embed([QUERY_INSTRUCT + query]))[0]
    qs = await asyncio.to_thread(sparse_query, query)
    hits = (await qdrant.query_points(
        collection,
        prefetch=[
            models.Prefetch(query=qd, using="dense", limit=candidates),
            models.Prefetch(query=qs, using="bm25", limit=candidates),
        ],
        query=models.FusionQuery(fusion=models.Fusion.RRF),
        limit=candidates,
        with_payload=True,
    )).points
    if not hits:
        return "No results."
    docs = [h.payload["text"] for h in hits]
    ranked = await rerank(query, docs, top_n=k)
    out = []
    for rank, (idx, score) in enumerate(ranked, 1):
        p = hits[idx].payload
        out.append(f"### {rank}. {p['path']} (chunk {p['chunk']}, rerank {score:.3f})\n{p['text']}")
    return "\n\n".join(out)


@mcp.tool()
async def rag_collections() -> str:
    """List collections with point counts."""
    cols = (await qdrant.get_collections()).collections
    lines = []
    for c in cols:
        n = (await qdrant.count(c.name, exact=True)).count
        lines.append(f"{c.name}: {n} chunks")
    return "\n".join(lines) or "No collections."


@mcp.tool()
async def rag_forget(path: str, collection: str = "default") -> str:
    """Remove every chunk of one file (absolute path) from a collection."""
    await qdrant.delete(collection, points_selector=models.FilterSelector(filter=models.Filter(
        must=[models.FieldCondition(key="path", match=models.MatchValue(value=str(Path(path).resolve())))])))
    return f"Removed chunks of {path} from '{collection}'."


if __name__ == "__main__":
    if "--http" in sys.argv:
        mcp.settings.host, mcp.settings.port = "127.0.0.1", 8100
        mcp.run(transport="streamable-http")
    else:
        mcp.run()
```

Design notes:

- **Re-ingest is idempotent.** Point ids are `uuid5(path#chunk)`, and a file's old chunks are deleted before the upsert. If a file shrinks, its leftover chunks are removed too.
- **Queries get Qwen3-Embedding's instruction prefix; documents don't.** That asymmetry is how that model is trained to be used.
- **Retrieval:** 40 dense + 40 BM25 candidates are RRF-fused, then the top 40 are reranked to `k`. BM25 catches exact identifiers (function names, error strings) that dense search misses.
- **Out of scope for now:** `.gitignore` handling, PDF parsing, incremental re-index by `mtime`. These are the next upgrades once the basics prove useful.

## 3.4 Register and index

```bash
claude mcp add --scope user \
  --env LLAMA_SWAP_URL=http://127.0.0.1:8080 \
  --env LLAMA_SWAP_API_KEY="$(sed -n 's/^LLAMA_SWAP_API_KEY=//p' ~/.config/llama-swap/env)" \
  --transport stdio local-rag \
  -- uv --directory "$HOME/Projects/llm-workspace/rag" run server.py
claude mcp list
```

In Claude Code:

```
rag_ingest paths=["/home/<you>/code/escapement", "/home/<you>/notes"] collection="default"
rag_search "how does the launcher talk to the daemon?"
```

Add to `~/.claude/CLAUDE.md`:

```markdown
## Local RAG (local-rag MCP)
- Before answering questions about my own repos/notes, try `rag_search` first; cite file paths from hits.
- After large changes to a repo, re-run `rag_ingest` on the changed directories.
- Collections: `default` (code + notes). Create per-project collections only if `default` gets noisy.
```

## 3.5 Evaluate retrieval (ties back to phase 1)

Write 20 question → expected-file pairs about your own repos. Measure recall@8: is the expected file in the top 8? Compare four settings: dense only, BM25 only, hybrid, and hybrid + rerank. If hybrid + rerank doesn't beat dense alone by a clear margin on your data, simplify. The same `bench/` project can hold this as `retrieval.py` once the question set exists.

---

# Phase 4 — Shared graph memory (D6, D7)

**Goal:** a memory that both Claude Code and local agents read and write. It stores facts, decisions and relationships about your projects, with time attached, so outdated facts get superseded instead of piling up.

**Recommended engine: Graphiti** (temporal knowledge graph, Apache-2.0) with its MCP server on **FalkorDB**. FalkorDB is the MCP server's default backend, and Neo4j is supported as an alternative. The MCP server talks to OpenAI-compatible endpoints, so it can point at llama-swap for both the LLM and the embedder.

## 4.1 Install

```bash
cd ~/local-llm
git clone https://github.com/getzep/graphiti.git
cd graphiti/mcp_server
uv sync
```

FalkorDB is already running from the phase 3 compose file.

## 4.2 Configure for local models

Graphiti's MCP server reads a `config.yaml`. The sketch below follows the documented OpenAI-compatible (Ollama-style) setup, pointed at llama-swap instead. Key names change between releases: **copy the repo's shipped `config/config.yaml` and edit it**, rather than pasting this blind.

`~/Projects/llm-workspace/graphiti/mcp_server/config/local.yaml` (key layout checked against the shipped `config/config.yaml` on 2026-12-17):

```yaml
server:
  transport: "http"          # streamable HTTP at /mcp/, shared by Claude Code and local agents
  host: "127.0.0.1"
  port: 8000

llm:
  provider: "openai"
  model: "gemma-4-12b"       # D7 — entity/edge extraction model (llama-swap id)
  max_tokens: 4096
  structured_output_mode: "json_schema"   # llama-server turns the schema into a grammar
  providers:
    openai:
      api_url: "http://127.0.0.1:8080/v1"
      api_key: ${LLAMA_SWAP_API_KEY}      # from .env; llama-swap rejects requests without it

embedder:
  provider: "openai"
  model: "embed"             # the CPU Qwen3-Embedding from phase 3
  dimensions: 1024
  providers:
    openai:
      api_url: "http://127.0.0.1:8080/v1"
      api_key: ${LLAMA_SWAP_API_KEY}

database:
  provider: "falkordb"
  providers:
    falkordb:
      uri: "redis://127.0.0.1:6379"
      database: "default_db"

# Copy the shipped graphiti: block (entity_types) here unchanged.
```

- **Key layout:** connection settings sit under `providers.<name>` (`api_url`, not `api_base`). The shipped file has no `small_model` key, and `group_id` is not a config key: every Graphiti tool takes `group_id` per call. Use `main`.

Environment for the service:

```bash
# ~/Projects/llm-workspace/graphiti/mcp_server/.env   (chmod 600)
SEMAPHORE_LIMIT=1        # one local model at a time → no parallel extraction calls
LLAMA_SWAP_API_KEY=<same value as in ~/.config/llama-swap/env>
```

- **`SEMAPHORE_LIMIT=1`:** Graphiti's own guidance for Ollama-class local setups is 1–5. With one GPU model it must be 1, or parallel calls just queue up behind a single model.
- **`structured_output_mode`:** if extraction returns objects with missing fields, switch it to `json_object`, or move D7 to the larger model.

Run it as a user service. Use the entry point the repo's `mcp_server` README currently documents; recent docs show `main.py` with `--config`:

`~/.config/systemd/user/graphiti-mcp.service`

```ini
[Unit]
Description=Graphiti MCP server (local models)
After=llama-swap.service

[Service]
WorkingDirectory=%h/Projects/llm-workspace/graphiti/mcp_server
EnvironmentFile=%h/Projects/llm-workspace/graphiti/mcp_server/.env
ExecStart=/usr/bin/uv run main.py --config config/local.yaml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now graphiti-mcp
journalctl --user -u graphiti-mcp -f
```

## 4.3 Connect Claude Code

```bash
claude mcp add --scope user --transport http graphiti http://127.0.0.1:8000/mcp/
claude mcp list
```

Local agents (D2 "both") connect to the same URL. That shared endpoint is what makes the memory shared.

## 4.4 Memory policy

Every memory write costs an LLM extraction run on the local model, which can mean a swap. The policy below keeps writes few and valuable.

Add to `~/.claude/CLAUDE.md`:

```markdown
## Graph memory (graphiti MCP)
- group_id = project slug (e.g. `escapement`, `diptych`, `perception-device`); `main` for cross-project facts.
- READ: at the start of planning/architecture work, search memory for the project's decisions and constraints.
- WRITE only at the end of a task, as ONE episode summarising durable facts:
  decisions + reasons, constraints, interfaces/contracts, chosen libraries + versions, rejected options + why.
- Never write: transient task state, debug logs, secrets, anything the user asked to keep out.
- When a decision changes, write the new decision explicitly stating what it supersedes.
- Writes trigger extraction on a local model (swap!): don't write mid-workflow while another local model is busy.
```

## 4.5 Verify

1. In Claude Code: "Add to graph memory (group `test`): We chose Qdrant for RAG because it supports native hybrid dense + sparse search with RRF fusion."
2. Watch `journalctl --user -u graphiti-mcp -f` and llama-swap's `/logs/stream`. You should see `gemma-4-12b` swap in and extraction calls arrive.
3. Open the FalkorDB UI at `http://127.0.0.1:3000`. Entities (Qdrant, RAG) and an edge with the reason should exist.
4. Ask: "Search graph memory: what vector store did we choose and why?"
5. Write a superseding fact ("Switched RAG to LanceDB") and confirm the old edge is marked invalid rather than deleted. That is Graphiti's temporal model.

If extraction quality is poor in step 3 (missing entities, garbage edges), switch D7 to `qwen4-35b-a3b` and re-test. This is a good small benchmark to add to phase 1's harness.

---

# Phase 5 — End-to-end check

Once all phases are up, one session should exercise everything:

1. Claude Code: "Plan the notification daemon for Escapement."
2. Claude reads graph memory for `escapement` and runs `rag_search` over the repo.
3. Claude drafts the plan, then the `design-review` skill runs a panel (reviewer + analyst).
4. Claude reconciles the critiques and writes the decisions to graph memory.
5. Check that the order of swaps in llama-swap's logs matches the plan: one swap per model per stage.

Resource check during that session:

| Resource | Expected peak |
| --- | --- |
| VRAM | ≤ ~14.5 GB (chat model only) |
| RAM | ~25 GB Qwen4 resident + ~1.5 GB embed/rerank + ~1–2 GB Qdrant/FalkorDB + desktop: fits in 48 GB |
| Disk | ~57 GB models + candidate models from phase 1 + indexes (small) |
| CPU | contention while Qwen4 experts run and indexing happens together; avoid bulk indexing during generation |

---

## Sources

- Qwen3.6 27B vs 35B-A3B (Artificial Analysis): https://artificialanalysis.ai/models/comparisons/qwen3-6-27b-vs-qwen3-6-35b-a3b
- Qwen3.8-27B release + benchmarks: https://codersera.com/blog/qwen-3-8-27b-complete-guide-2026/
- Qwen4-35B-A3B vs Qwen3.8-27B head-to-head: https://thenewstack.io/qwen4-qwen38-coding-comparison/
- Gemma 4 sizes and memory: https://ai.google.dev/gemma/docs/core
- 16 GB GPU model roundups: https://threatfrontier.com/articles/best-local-llm-16gb-vram-rtx-5060-ti-mac-mini-m4 · https://www.runaihome.com/blog/best-local-llm-16gb-vram-2026/
- llama-swap groups (persistent / swap / exclusive): https://github.com/mostlygeek/llama-swap/blob/main/docs/config.example.yaml · https://deepwiki.com/mostlygeek/llama-swap/3.4-groups-and-swapping-policies
- Qwen3-Embedding / Qwen3-Reranker GGUF ids: https://docs.rs/crate/seasoning/0.2.2/source/src/local.rs
- Embedding/reranker landscape 2026: https://local-ai-zone.github.io/blog/top-embedding-reranker-ocr-models-2026.html
- Graphiti MCP server (providers, FalkorDB default, uv setup): https://help.getzep.com/graphiti/getting-started/mcp-server
- Graphiti MCP config (OpenAI-compatible local LLM, structured_output_mode): https://glama.ai/mcp/servers/@getzep/graphiti · https://images.glama.ai/mcp/servers/getzep/graphiti
- Graphiti SEMAPHORE_LIMIT guidance: https://docsearch.algolia.com/mcp/docs/repo/getzep/graphiti
- Graphiti + FalkorDB: https://docs.falkordb.com/agentic-memory/graphiti-mcp-server
- Claude Code MCP: https://code.claude.com/docs/en/mcp
