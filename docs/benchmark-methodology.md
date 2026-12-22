# Phase 1 benchmark: method and model reference

As of 2026-12-22 · Companion to `benchmark.md` (the running log: every run, decision and changelog entry).
This file explains how the benchmark was built and run, and gives one reference card per model.

Contents:
1. Goal and outcome
2. Machine and software
3. Harness: how one answer is produced
4. Sandbox
5. Same conditions for every model: entries, fit, effort
6. Categories and task suites
7. Scoring, judging and the decision rule
8. Run procedure, step by step
9. Model reference cards
10. Lessons, caveats and known gaps
11. Reproducing a run

---

## 1. Goal and outcome

Phase 1 picks one local model per role for the llama-swap stack, by measurement rather than by reputation.
Each role got its own task suite, every candidate ran the suite under the same conditions, and Claude scored the answers blind.

Roles decided so far:

| Role | Winner | Score | Runner-up | Decided |
| --- | --- | --- | --- | --- |
| planner | qwen4-35b-a3b (UD-Q4_K_XL) | 86.7 | qwen4-35b-a3b-gsq 86.9 (tie, slower) | 2026-12-18 |
| coder | inkling-2-mini-gsq (IQ3_S) | 82.5 | swift-qwen4-35b-a3b 80.3 | 2026-12-18 |
| analyst | qwen4-35b-a3b (alias of planner) | 84.7 | swift-qwen4-35b-a3b 72.6 | 2026-12-19 |
| reviewer | inkling-2-mini (UD-Q3_K_XL) | 97.6 | inkling-2-mini-gsq 95.6 | 2026-12-22 |
| ui | inkling-2-mini (UD-Q3_K_XL) | 84.1 | swift-qwen4-35b-a3b 88.5 (kept as ui-2) | 2026-12-22 |
| ui-2 | swift-qwen4-35b-a3b | 88.5 | — | 2026-12-22 |
| fast / vision | gemma-4-12b (UD-Q4_K_XL) | 91.7 | ternary-bonsai 92.1 (text tasks only, 20× slower) | 2026-12-22 |
| docs (long-form writing) | ternary-bonsai-2.5-27b (Q2_0-mtp) | 92.1 on the 10 document tasks | gemma-4-12b 87.7 | 2026-12-22 |
| extraction | gemma-4-12b (UD-Q4_K_XL) | 98.1 | lfm2.5-24b-a2b 89.5 | 2026-12-22 |

The ui pick was made before judging. Judging then put swift-qwen4 4.4 points ahead, so both are kept: `ui` and `ui-2`.

---

## 2. Machine and software

| Item | Value |
| --- | --- |
| GPU | RTX 5070 Ti 16 GB (Blackwell, `sm_120`), driver 620.85.02 |
| CPU / RAM | Ryzen 7 9700X (8C/16T), 48 GB DDR5 |
| OS | CachyOS, Hyprland desktop running during all runs |
| Inference | llama.cpp b13423 (commit 77d428cd1), built from `src/llama.cpp` |
| Router | llama-swap on `127.0.0.1:8080`, one model loaded at a time, API key required |
| Agent harness | Pi 1.10.0 (`@earendil-works/pi-coding-agent`), pinned in `bench/.pi-runtime` |
| Sandbox | bubblewrap + `systemd-run --user --scope` (systemd 262) |
| Toolchains in the sandbox | rustc/cargo 1.100 (offline), `x86_64-unknown-none` target, gcc 16 / clang 23 with ASan, UBSan and TSan, QEMU with KVM, headless Firefox 162 |
| VRAM budget | peak ≤ 14.5 GB total, desktop included, during a prompt of about 75 % of the category context |

The VRAM budget leaves about 1.5 GB for Hyprland, the browser and the compositor, so a benchmarked configuration is one that can also run day to day.

---

## 3. Harness: how one answer is produced

Files: `bench/bench.py` (driver), `bench/piproxy.py` (API proxy), `bench/sandbox.py` (isolation), `bench/render.py` (UI screenshots), `bench/models.yaml` (single manifest), `bench/tasks/*.yaml` (suites), `bench/fixtures/` (task inputs), `bench/keys/` (answer keys, never mounted for models).

```
bench.py run <category>
  │ for each model: unload everything, start the model's bench entry b-<id> in llama-swap
  │ for each task × repeat:
  ▼
sandbox (bwrap, no network, throwaway copy of the fixture)
  └─ pi --mode json --no-session      ← same agent loop and system prompt for every model
       │ unix socket (socat)
       ▼
piproxy.py on the host
  · adds the API key (the sandbox never holds it)
  · allows only POST /v1/chat/completions and GET /v1/models, only for the model under test
  · injects the category's reasoning effort, mapped to the model's own chat template
  · clamps max_tokens, logs tokens, speed and finish for every call → results/<run>/calls/
       │
       ▼
llama-swap :8080 → llama-server (b-<id>)
  │
  ▼
grading (exact key / tests / F1 / screenshots) → results/<run>/raw.jsonl
```

Tools per category:
- Prompt-only categories (planner, analyst, reviewer, fast, extraction) get `read, grep, find, ls`. There is no shell, so a model cannot brute-force an exact answer by running code.
- Fixture categories (coder, ui) also get `bash, edit, write`. The model edits files and runs cargo, g++, QEMU or the screenshot preview itself, as an agent would.

Grading of fixture tasks always starts from a fresh fixture copy. Only the task's own files are taken from the model's work, so a model that edits the tests or the build files gains nothing.

Each answer has a hard 1800 s (30 min) wall-clock deadline. At the deadline the stream is closed, and fixture tasks are graded on whatever files the model left.

A `--harness direct` mode (one streamed chat call, no agent) is kept for comparison runs.

---

## 4. Sandbox

Two separate things run untrusted: the model servers, and the code that models write.

| Layer | Isolation | Verified by |
| --- | --- | --- |
| llama-swap service (`~/.config/systemd/user/llama-swap.service.d/sandbox.conf`) | `ProtectSystem=strict`, `ProtectHome=read-only` with only the model cache writable, `NoNewPrivileges`, `RestrictNamespaces`, kernel and cgroup protections, `MemoryMax=42G`; models load with `--offline` | Writes to `$HOME` and `/usr` fail, new namespaces fail, the GPU stays visible, load speed unchanged |
| Model-written code (`bench/sandbox.py`) | `systemd-run --user --scope` (6 GB memory, 4 CPUs, 512 tasks, no swap) around `bwrap --unshare-all --cap-drop ALL`: no network, read-only `/usr` and `/etc`, `$HOME` not mounted, throwaway work dir, wall-clock kill | `bench/escape_test.py`: 8 of 8 attacks blocked (write `$HOME`, read `~/.ssh`, reach the internet, reach `localhost:8080`, write `/usr`, fork bomb, 20 GB allocation, timeout) |
| Pi agent | Pi and every tool call it makes run inside the code sandbox; its only network path is socat to the proxy socket | Probes from inside: unload API 403, other model 403, internet blocked, API key absent |

Known gap: llama-swap's own network egress is not blocked. `IPAddressDeny=` needs root and is ignored by the user service manager. A root nftables rule for the user's UID would close it.

---

## 5. Same conditions for every model

**Bench entries.** For each category, `bench.py up <cat>` writes a block of `b-<id>` entries into `~/.config/llama-swap/config.yaml`, generated from `models.yaml`. Every entry in a category shares:
- the category's fixed context (`-c`), with `-np 1` (one slot);
- a q8_0 KV cache (`-ctk q8_0 -ctv q8_0`);
- flash attention and the shared `common` flags (`--offline --jinja -fa on --threads 8`);
- the sampling from the model's own model card or `generation_config.json`.

`bench.py down <cat>` removes the block afterwards. Live entries are never rewritten.

**Fit.** `bench.py fit <cat>` loads each model and sends a prompt of about 75 % of the context, sampling VRAM every 100 ms with `nvidia-smi`.
- MoE models with experts in RAM: `--n-cpu-moe` starts from the manifest value and steps by 2 until peak VRAM sits just under 14.5 GB.
- Dense and all-GPU models: llama.cpp auto-fit with `-fitt 1536` (keep 1.5 GB free).
- The fit records peak VRAM, the chosen `--n-cpu-moe`, prompt tok/s and generation tok/s at that depth (`bench/state/fit.json`).

**Reasoning effort.** Each category sets one effort level (low, medium or high). The proxy maps it onto each model family's template, because the families name their levels differently:

| Family | low | medium | high |
| --- | --- | --- | --- |
| qwen4 | `reasoning_effort: low` | `high` (template has no medium) | `high` |
| qwen3.8 (bonsai) | `low` | `medium` | `xhigh` |
| gemma4 | thinking off | thinking on | thinking on |
| gpt-oss | `low` | `medium` | `high` |
| inkling | template default (0.9 = high) | template default (0.9 = high) | template default (0.9 = high) |
| ornith, flint, glimmer, lfm, nanbeige | template default | template default | template default |

Inkling's template does accept `reasoning_effort` (none 0, minimal 0.1, low 0.2, medium 0.7, high 0.9, xhigh/max 0.99), but the bench manifest had no mapping for it, so every Inkling answer ran at its default 0.9. That matches the high-effort categories (planner, coder, reviewer) but not ui, which asked for medium: Inkling's ui answers ran at high, which partly explains their length and its 5 of 6 deadline hits. The live MCP bridge now maps the effort scale onto these names.

**Per model run.** Before each model, the driver unloads everything and waits 3 s, so VRAM peaks are not polluted by the previous model.

---

## 6. Categories and task suites

| # | Category | Tasks | Context | max_tokens | Effort | Repeats | Answers |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | smoke (pipeline check) | 3 | 32K | 4096 | low | 1 | 9 |
| 1 | planner (reasoning) | 20 | 64K | 32768 | high | 2 | 240 |
| — | mtp256 / base256 (speed only) | 0 | 256K | 512 | off | — | speed probes |
| 2 | coder (OS/kernel, Rust/C++) | 18 | 64K | 32768 | high | 1 | 108 |
| 3 | analyst (system design) | 12 | 64K | 32768 | high | 2 | 72 |
| 4 | reviewer | 15 | 64K | 32768 | high | 2 | 180 |
| 5 | ui (rendered design) | 2 | 64K | 32768 | medium | 3 | 36 |
| 6 | fast / docs / vision | 15 | 128K | 8192 | low | 2 | ~110 (text-only models skip 5 image tasks) |
| 7 | extraction | 12 | 32K | 8192 | low | 2 | 96 |

Every suite was reviewed before its run by the local panel (gpt-oss-20b and qwen4-35b-a3b at effort high). Claude accepted or rejected each point with a reason; the accepted fixes are listed in `benchmark.md`.

### 6.1 planner — 20 tasks
- 8 exact-answer tasks with keys computed by brute force: 2-worker scheduling, cache simulation, x86_64 paging, buddy allocator, C++ memory-model litmus tests, rate-monotonic response time, a liars puzzle, bit counting.
- 12 plans judged on a rubric: frame allocator, async runtime, journaling, RISC-V port, SMP bring-up, capability IPC, C++→Rust migration, MPMC queue, TCP/IP stack, p99 latency hunt, crash-safe KV store, Wayland shell.

### 6.2 coder — 18 tasks, all test-graded
Every task has visible tests and hidden tests; hidden tests are removed from the model's copy and run only at grading. `bench/keys/verify_coder.py` proves for each task that the stub fails and the reference passes through the real grading path.

| Language | Tasks |
| --- | --- |
| Rust (9) | SPSC lock-free ring, bitmap frame allocator (16 GiB alloc-all must stay fast), x86_64 page-table walker (huge pages, PAT trap), ELF64 parser (vs `readelf`, mutation fuzz, no panics), slab allocator, futex mutex via raw `syscall` asm (CPU-time test catches spinning), VMA manager (random ops vs a page model), GPT reader (CRC32, backup header), no_std kernel booted in QEMU (serial, IDT, int3 handler stub, register-preservation probe) |
| C++ (6) | epoch-based reclamation (Treiber stack under ASan, grace-period test), intrusive list (UBSan), fixed pool (odd sizes, misalignment traps), MPMC queue (TSan, capacity-1 trap), mmap file (fd and mapping leak checks), timer wheel (2^40 jump, 1M timers) |
| C (3) | buddy allocator, ticket spinlock (failed trylock must not take a ticket; wrap-around), freestanding `ksnprintf` (differential vs libc, no libc symbols) |

### 6.3 analyst — 12 system-design tasks
Each prompt hides a constraint that rules out the obvious design (a 50 ms write budget below the cross-region round trip, 1.55 PB of telemetry against 184 TB of disk, a single loader thread defeating NUMA first-touch, two of three Raft nodes in one zone). The first rubric items check that the answer notices it. Topics: microkernel IPC, LFS on zoned NVMe, NUMA allocator, Raft failure modes, telemetry pipeline, PREEMPT_RT controller, geo-replicated cart, buffer pool vs mmap, async runtime head-of-line blocking, OTA updates, erasure-coded store, plugin sandbox.

### 6.4 reviewer — 15 tasks, 69 planted defects
3 Rust `unsafe`/soundness, 3 C++ concurrency, 1 C++ UB grab-bag, 3 Linux kernel (IRQ/spinlock, RCU publish, DMA ring ordering), 1 async Rust (Tokio), 1 Rust locking, 3 designs (Redis lease lock, cache invalidation, payment idempotency). Every task also holds correct code that looks suspicious, to catch false positives.

### 6.5 ui — 2 briefs written by the user, judged on screenshots
- **ui-shell "Horologium":** a dark-locked, wallpaper-reactive, horological clay-gothic Wayland shell preview in HTML/CSS/JS. The palette must come from the wallpaper's pixels at runtime. Rendered at 1920×1080 once per wallpaper (3 wallpapers drawn at random from `~/Pictures/Wallpapers`: a neon city, a bright pink/teal illustration as the dark-lock stress test, worn playing cards), clock frozen with `?wall=N&time=HH:MM`.
- **ui-blog "Field Notes from the Interior":** home and post pages from provided copy, full-page shots at 1440 px and 390 px.
- Renderer: `bench/render.py` serves the page over HTTP inside the sandbox (Firefox taints canvas on `file://`) and drives headless Firefox through Marionette. Mobile uses a 390 px iframe because Firefox's minimum window is about 500 px. `./preview.sh` gives the model the same screenshots the judge sees.
- Fonts: bundled OFL fonts (Cinzel, Cormorant Garamond, Fraunces, IM Fell English, UnifrakturMaguntia) plus system fonts including Material Symbols Rounded.

### 6.6 fast / docs / vision — 15 tasks
- 10 document tasks judged on a rubric: on-call handoff from seven hours of logs, RFC summary in ≤ 250 words, code summary, meeting action items, release notes from commits, README, config migration guide, C API reference, PR description, blameless postmortem.
- 5 vision tasks with exact answers: chart p99 lookup, architecture-diagram path, terminal compile error (file and line), table count, line-chart restart hour. Text-only models (lfm2.5, bonsai) skip these and are scored over the tasks they ran.

### 6.7 extraction — 12 tasks
Entity and relation extraction to JSON with fixed entity and relation types, graded automatically by F1 against gold labels (acquisition, security advisory, dependencies, people, incident, research, supply chain, open source, funding, cloud region, a denial, a vulnerability chain). Grading folds accents (Gdańsk = Gdansk). The rules state edge cases outright ("X-based" counts as `headquartered_in`; "registered in", an office or a plant does not). This category picks the extraction model for phase 4's graph memory (decision D7).

---

## 7. Scoring, judging and the decision rule

**Per answer, 0–100:**

| Task kind | Score |
| --- | --- |
| Exact answer | 100 or 0, from a `FINAL:` line checked against the key (markdown wrappers accepted; numeric answers take the first number) |
| Coder | tests 70 % + rubric 30 % |
| Reviewer | F1 of planted defects found (each counts only if correctly explained) against false positives |
| Extraction | entity and relation F1 against gold |
| UI | judged rubric 85 % (8 items) + auto checks 15 % (every shot rendered, no horizontal overflow, no external resources) |
| Everything else | judged rubric |

**Rubrics** are anchored per item: 0 = missing or wrong, 1 = present but vague or partly wrong, 2 = correct, specific and complete. A false technical claim caps its item at 0. There is no bonus for length or style.

**Model score** = mean of the model's task means, over the tasks it ran (n shown), ± the standard deviation of the task means.

**Blind judging** (`.claude/skills/bench-judge`): `bench.py pack` shuffles each task's answers under letters A, B, C … and writes `judge/<task>.md` plus a `key.json` the judge does not open until all scores are written. The judge reads the task and fixture first and decides what full marks look like before reading any answer, scores each answer on its own, and re-reads any pair within 1 point. Only Claude judges; local models never judge.

**Bad answers:** an error, a deadline hit, `finish=length` or an empty answer. A model with more than 10 % bad answers is dropped.

**Decision rule:** best score within the time budget. Within 3 points, the faster model wins. Coder ranks by tests first. Reviewer may keep two models that catch different defects. The user makes the final pick.

---

## 8. Run procedure, step by step

For each category, in the order planner → coder → analyst → reviewer → ui → fast → extraction:

1. **Write and review the suite.** Tasks, fixtures and keys; the local panel critiques it; Claude accepts or rejects each point.
2. **Download** the challengers (`bench.py pull <cat>`), or by Free Download Manager into `models/manual/<id>/` for large multi-part files.
3. **Bring up** the bench entries (`bench.py up <cat>`).
4. **Fit** (`bench.py fit <cat>`): VRAM, `--n-cpu-moe`, speeds.
5. **Run** (`bench.py run <cat> --name <cat>-all`), usually as a background script in `bench/state/run-<cat>.sh` with its log beside it.
6. **Pack and judge:** `bench.py pack` writes the blind packs; Claude scores into `scores.jsonl`.
7. **Report** (`bench.py report results/<run>`): `report.md` with rankings, per-task means, bad answers, speed and VRAM.
8. **Record** results and observations in `benchmark.md`.
9. **User picks** the winner, saved in `bench/state/winners.json`.
10. **Clean up:** `bench.py down <cat>`, then `bench.py prune <cat> --keep <winner> --yes`. Prune never deletes a live model, a recorded winner, or a model a later category still lists.

Runs that broke midway (a proxy timeout in coder, a dropped model in analyst and fast) were resumed for the remaining models and merged into one `-all` or `-merged` folder before packing.

---

## 9. Model reference cards

Sizes are on-disk download sizes. Speeds are from the fit at the category's context, generation at about 75 % context depth. Scores are the category model score (0–100).

### qwen4-35b-a3b (UD-Q4_K_XL) — planner, analyst · live
| | |
| --- | --- |
| Source | `unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL`, 36.2 GB incl. its 11.5 GB n-gram table |
| Architecture | MoE 35B total / 3B active, plus an n-gram table read from SSD; released 2026-12-04 |
| Placement | experts split GPU/RAM: `--n-cpu-moe` 23–25 at 64K, 29 at 256K; `--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU` |
| Sampling | temp 1.0, top-p 0.95, top-k 20, min-p 0 |
| Speed | 64K: ~1070 prompt tok/s, 72 gen tok/s at 14.2 GB · 256K: 55–73 gen tok/s |
| Results | planner 86.7 (2nd, tie; best plan score 83.5, 0 bad answers) · coder 77.5 (3rd) · analyst **84.7 (1st, 11 of 12 tasks)** · ui 74.5 (3rd; best blog 93, weak shell 56) |
| Verdict | Planner and analyst. Most reliable model in the lineup. MTP at 256K not worth it (+/−20 %, inconsistent). |

### qwen4-35b-a3b-gsq (ISTA GSQ-RCO Q4_K_S) — planner challenger · deleted 2026-12-22
| | |
| --- | --- |
| Source | `ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF`, Q4_K_S 20.9 GB + separate BF16 n-gram 41.0 GB (`-m` + `--ple`) |
| Architecture | same model as qwen4, ISTA's per-layer quantization |
| Placement | `--n-cpu-moe` 17 at 64K (14.4 GB), 25–27 at 256K |
| Speed | 85 gen tok/s at 64K; 70–83 at 256K (fastest of the Qwen4 builds) |
| Results | planner **86.9 (1st by 0.2)**: 100 on exact tasks, 79.8 on plans, 1 timeout, run took 70 % longer than UD |
| Verdict | Tied with UD on quality, slower end to end because it thinks longer, and needs the extra 41 GB file. Deleted 2026-12-22 (58 GB). |

### swift-qwen4-35b-a3b (Q4_K_M) — ui-2
| | |
| --- | --- |
| Source | `ukisai/Swift-Qwen4-35B-A3B-GGUF:Q4_K_M`, 35.2 GB in two parts, incl. n-gram file |
| Architecture | Qwen4 35B-A3B fine-tune; vendor claims ~50 % fewer thinking tokens |
| Placement | `--n-cpu-moe` 21 at 64K (14.3–14.6 GB), 27–31 at 256K |
| Speed | ~1170–1210 prompt tok/s, 75–77 gen tok/s at 64K |
| Results | planner 74.6 (4th, 4 timeouts) · coder 80.3 (2nd; only model to pass the QEMU int3 kernel and `ksnprintf`; 0 bad answers, fastest suite at 65 min) · analyst 72.6 (2nd, shallower) · ui **88.5 (1st; shell 89, blog 88)** |
| Verdict | Second ui model and a good second opinion on bare-metal code, where the coder winner is weak. |

### inkling-2-mini (UD-Q3_K_XL) — reviewer, ui
| | |
| --- | --- |
| Source | `unsloth/Inkling-2-Mini-GGUF`, UD-Q3_K_XL 13.6 GB (manual download) |
| Architecture | MoE 26.4B / 3.4B, text + image (run with `--no-mmproj`); released 2026-11-20 |
| Placement | all on GPU, auto-fit, 14.4 GB at 64K (tight) |
| Sampling | temp 1.0 (`generation_config.json`); no effort mapping, template default |
| Speed | ~1690 prompt tok/s, 72–73 gen tok/s at 64K |
| Results | planner 80.6 (3rd; strongest single plans, uneven) · coder 68.1 (5th) · reviewer **97.6 (1st; 134/138 defects, 2 false positives)** · ui 84.1 (2nd; 5 of 6 answers hit the 30 min deadline; median 123K output tokens) |
| Verdict | Best reviewer by a wide margin; only model to explain the SPSC ring ordering defects reliably. Very verbose: give it time and token room. |

### inkling-2-mini-gsq (ISTA GSQ-RCO IQ3_S) — coder
| | |
| --- | --- |
| Source | `ISTA-DASLab/Inkling-2-Mini-GSQ-RCO-GGUF:IQ3_S`, 11.4 GB |
| Architecture | same as inkling-2-mini, ISTA quantization |
| Placement | all on GPU, 12.6 GB at 64K |
| Speed | ~1780 prompt tok/s, 100–122 gen tok/s at 64K (fastest strong model) |
| Results | coder **82.5 (1st; 15/18 tests; only MPMC pass)** · reviewer 95.6 (2nd; half UD's suite time) |
| Verdict | Coder. Weak on bare-metal (QEMU int3, `ksnprintf`) and the VMA manager: check those outputs or ask swift-qwen4. |

### gpt-oss-20b (MXFP4) — former reviewer · deleted 2026-12-22
| | |
| --- | --- |
| Source | `ggml-org/gpt-oss-20b-GGUF`, ~12–13 GB |
| Architecture | MoE 21B / 3.6B; always reasons (low is the floor) |
| Placement | all on GPU, 13.0 GB at 64K |
| Speed | ~7700 prompt tok/s, 145–211 gen tok/s (fastest in the lineup) |
| Results | smoke 94.4 · reviewer 74.9 (last; 28 false positives, misses subtle defects) |
| Verdict | Replaced as reviewer. Useful only where raw speed matters more than precision. |

### gemma-4-12b (UD-Q4_K_XL) — fast, vision, extraction · live
| | |
| --- | --- |
| Source | `unsloth/gemma-4-12b-it-GGUF:UD-Q4_K_XL`, ~7.5 GB + mmproj ~175 MB + MTP drafter |
| Architecture | dense 12B, vision |
| Placement | all on GPU, 10.8 GB at 128K |
| Speed | ~2200 prompt tok/s, 89 gen tok/s at 128K (live entry adds `--spec-type draft-mtp`) |
| Results | smoke 61.1 (burned 4096 tokens on a counting question) · fast **91.7 (10/10 vision, 0 bad answers, 3 s per answer)** · extraction **98.1 (best on 10 of 12)** |
| Verdict | fast, vision and extraction (docs went to ternary-bonsai). Weak spot: triage of long logs (misjudged an expiring TLS certificate as noise). |

### gemma-4-e2b (Q8_0) — fast / extraction challenger · deleted 2026-12-22
| | |
| --- | --- |
| Source | `unsloth/gemma-4-E2B-it-GGUF:Q8_0`, 5.1 GB + mmproj 1.0 GB |
| Architecture | dense 2.3B effective (5.1B with per-layer embeddings), vision; mostly 512-token sliding-window attention, 1 KV head, so its KV cache is tiny |
| Placement | all on GPU, 5.5 GB at 128K |
| Speed | ~15400 prompt tok/s, 101 gen tok/s at 128K |
| Results | fast 67.5 (vision 6/10; terminal screenshot 0/2) · extraction 73.4 (recall 0.76) |
| Verdict | Fast and tiny but misses too much. Deleted. |

### lfm2.5-24b-a2b (UD-Q3_K_XL) — fast / extraction challenger · deleted 2026-12-22
| | |
| --- | --- |
| Source | `unsloth/LFM2.5-24B-A2B-GGUF:UD-Q3_K_XL`, 11.0 GB |
| Architecture | MoE 24B / 2B, hybrid (mostly convolution layers, few attention layers), text only, always reasons |
| Placement | all on GPU, 13.4 GB at 128K |
| Speed | ~6850 prompt tok/s, 169 gen tok/s at 128K |
| Results | fast 77.5 (docs only; invented incidents in the log handoff) · extraction 89.5 (2nd) |
| Verdict | Fastest generator but always reasons, so 10× slower per answer than gemma-12b and less accurate. Deleted. |

### ternary-bonsai-2.5-27b (Q2_0-mtp) — docs · live
| | |
| --- | --- |
| Source | `prism-ml/Ternary-Bonsai-2.5-27B-GGUF:Q2_0-mtp`, 7.9 GB |
| Architecture | ternary (1.76 bits per weight) Qwen3.8-27B with an MTP head; dense |
| Placement | all on GPU, 11.6 GB at 64K, 14.2 GB at 128K |
| Speed | ~1790 prompt tok/s, 61 gen tok/s at 64K; 47 at 128K |
| Results | analyst 62.8 (3rd; 4 of 24 hit the 32K token limit) · reviewer 83.9 (5th; 29 on the SPSC ring) · fast **92.1 on docs (best writer)**, 2 of 20 hit the 8K cap, 65 s median |
| Verdict | The `docs` role: best long-form writer, but slow (~65 s per answer at effort low) and text only. Thinks very long at high effort (median 19K tokens on analyst), so keep effort low or medium and give it token room. |

### nanbeige4.3-3b (Q8_0) — extraction challenger only · deleted 2026-12-22
| | |
| --- | --- |
| Source | `Nanbeige/Nanbeige4.3-3B-GGUF:Q8_0`, 4.4 GB; QAT quants; released 2026-12-08 |
| Architecture | dense 3B, text only, **looped**: 22 physical layers run twice (`nanbeige.num_loops = 2`), 44 logical layers, each with its own KV; 48 query heads, 8 KV heads × 128, all full attention |
| Placement | at 128K its KV needs ~12.5 GB (q8_0); with weights that exceeds 16 GB, so auto-fit spilled to the CPU: 14.8 GB VRAM, 844 prompt tok/s, **5.8 gen tok/s** |
| Results | dropped from fast on 2026-12-22 · extraction 86.9 at 32K (on GPU, 88 tok/s; perfect on the two hardest passages, 50 on the incident) |
| Verdict | Not usable at 128K on 16 GB. Forcing one loop (`--override-kv nanbeige.num_loops=int:1`) would fit but likely breaks the model, which was trained to run its stack twice. |

### Deleted models

| Model | Source / quant | Architecture | Best result | Why deleted |
| --- | --- | --- | --- | --- |
| gemma-4-26b-a4b | `unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q4_K_XL`, 17.0 GB, `--n-cpu-moe` 10 | MoE 25.2B / 3.8B | planner 69.2 (5th) · ui 53.1 (last) | Shallow plans; ui shells showed raw icon text and plain clocks |
| gemma-4-26b-a4b-gpu | same repo, UD-Q3_K_XL 12.9 GB, all GPU | same | reviewer 87.3 (3rd; very precise, 2 false positives, finds 80 %) | Reviewer loser |
| muse-glimmer-30b | `unsloth/Muse-Glimmer-30B-GGUF:UD-Q3_K_XL`, 13.4 GB, q8_0 KV | dense 29.6B incl. vision | reviewer 86.1 (4th; 15 false positives) · ui 54.8 | Reviewer and ui loser; slowest (49 tok/s) |
| ornith-1.5-35b-a3b | `ornith-ai/Ornith-1.5-35B-A3B-GGUF:Q4_K_M`, 21.7 GB, `--n-cpu-moe` 18 | MoE ~35B / ~3B | planner 59.0 (last) · coder 54.2 (last) · ui 61.0 | Last in two categories; answered in a few lines, overflowed context once |
| flint-v1.1 | `unsloth/flint-v1.1-GGUF:UD-Q4_K_XL`, 25.1 GB | MoE 39.8B / 2.5B | coder 71.4 (4th; median 40.7K output tokens, 9 min per task) | Coder loser |
| qwen3.8-27b-q3 | UD-Q3_K_XL 13.2 GB | dense 27.8B | not run | Dropped before analyst: 20.9 tok/s at 64K |
| devstral-small-2 | — | dense 24B | not run | Dropped before coder: 64K context did not fit, 6 tok/s |

---

## 10. Lessons, caveats and known gaps

- **Small repeat counts.** Coder ran 1 repeat, most categories 2, ui 3. Gaps under about 3 points are inside the noise, which is why the decision rule prefers the faster model there.
- **Verbose models pay at the deadline.** Inkling (ui) and bonsai (analyst) lost points to the 30 min deadline or the 32K token cap. Their scores are floors.
- **Judging leak in ui (fixed).** Judge packs listed screenshot paths containing the model id. Fixed on 2026-12-22: `bench.py pack` copies shots to `judge/shots/<task>-<label>/`. The ui run was judged from relabelled copies, but it is not fully blind.
- **Architecture matters more than parameter count for context cost.** A "3B" looped model (nanbeige) needed more KV than a 24B hybrid (lfm2.5) or a sliding-window 5B (gemma-e2b).
- **MTP speculative decoding** is not worth enabling on 16 GB at long context: about half the drafts are accepted, and its head pushes 2–4 more expert layers to the CPU.
- **Common false claims** seen while judging: invented API names (`MADV_NOHEAP`, `MBIND_LOCAL`), "an in-process wasm loop cannot be interrupted" (wasmtime epochs can), "`dma_alloc_coherent` memory is not zeroed", deadlocks that cannot happen.
- **Sandbox gap:** llama-swap's own network egress is not blocked (needs a root nftables rule).

---

## 11. Reproducing a run

```bash
cd ~/Projects/llm-workspace/bench
uv run bench.py list <cat>                 # what is cached
uv run bench.py pull <cat>                 # download challengers
uv run bench.py up <cat>                   # write b-<id> entries into llama-swap
uv run bench.py fit <cat>                  # VRAM fit + speeds → state/fit.json
uv run bench.py run <cat> --name <cat>-all # writes results/<date>-<cat>-all/
# judge: run the bench-judge skill on results/<run>/judge/*.md → scores.jsonl
uv run bench.py report results/<run>       # report.md
uv run bench.py down <cat>
uv run bench.py prune <cat> --keep <winner>        # dry run
uv run bench.py prune <cat> --keep <winner> --yes  # delete losers
```

Useful run options: `--models a,b` (subset), `--only task1,task2` (subset of tasks), `--repeats N`, `--deadline S`, `--harness direct`.
