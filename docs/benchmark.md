# Local model benchmark — phase 1

The shared record for choosing a model per role. Updated after every step: downloads, fits, runs, judging, decisions.
Harness: `bench/` (`bench.py`, `sandbox.py`, `models.yaml`, `tasks/`). Plan: `bench/PLAN.md`.

## Machine and method

| Item | Value |
| --- | --- |
| GPU | RTX 5070 Ti 16 GB (driver 620.85.02) |
| CPU / RAM | Ryzen 7 9700X, 48 GB DDR5 |
| llama.cpp | b13423 (commit 77d428cd1) |
| VRAM target | peak ≤ 14.5 GB total (desktop included) during a ~75%-of-context prompt |

- **Harness: Pi 1.10.0** (`@earendil-works/pi-coding-agent`, pinned in `bench/.pi-runtime`). Each task runs as `pi --mode json --no-session` inside the code sandbox, so every model gets the same agent loop and system prompt.
  - Tools: `read,grep,find,ls` for prompt-only tasks (planner, analyst, reviewer, fast, extraction). Reasoning stays reasoning: no shell to brute-force exact answers.
  - Tasks with a project fixture (coder, ui) also get `bash,edit,write`. The model edits files and runs cargo, g++, QEMU and Firefox itself.
  - Pi reaches the model only through a host proxy on a unix socket. The proxy adds the API key (the sandbox never sees it), allows only `POST /v1/chat/completions` and `GET /v1/models` for the model under test, sets the category's effort per model family, clamps `max_tokens`, and logs tokens, speed and `finish` for every call (`results/<run>/calls/`).
  - Grading of fixture tasks uses a fresh fixture copy, with only the task's own files taken from the model's work. Edits to tests or build files don't count.
  - `--harness direct` (one streamed chat call) is kept for comparison.
- **Same conditions per category:** every model in a category runs from a bench copy of its llama-swap entry (`b-<id>`) with the category's fixed context, q8_0 KV cache, `-np 1`, its model-card sampling, and the category's reasoning effort mapped to its own template.
- **Fit:** MoE models get `--n-cpu-moe` stepped by 2 until peak VRAM is just under the target; dense and all-GPU models use llama.cpp's auto-fit with 1.5 GB kept free.
- **Scores (0–100 per answer):**
  - exact-answer tasks: 100 or 0, from a `FINAL:` line checked against keys computed by brute force (`bench/keys/`)
  - coder tasks: tests 70 % plus rubric 30 %
  - reviewer tasks: F1 of planted defects found against false positives
  - extraction tasks: entity and relation F1 against gold labels
  - every other task: the judged rubric
- **Model score:** the mean over the tasks the model actually ran (n shown), ± sd of the task means.
- **Judging:** Claude judges blind (`.claude/skills/bench-judge`). Packs are shuffled under letters, rubric anchors are 0/1/2, and close calls get a second pass. Local models never judge.
- **Bad answers:** errors, deadline hits (30 min), `finish=length` or an empty answer. A model with more than 10 % bad answers is dropped.
- **Decision rule:** best score within the time budget; within 3 points, the faster model wins. Coder ranks by tests first. Reviewer may keep two models that catch different defects.

## Sandbox

| Layer | What it does | Checked |
| --- | --- | --- |
| llama-swap service (`llama-swap.service.d/sandbox.conf`) | `ProtectSystem=strict`, `ProtectHome=read-only` with only the model cache writable, `NoNewPrivileges`, `RestrictNamespaces`, kernel and cgroup protections, `MemoryMax=42G` | Writes to `$HOME` and `/usr` fail, new namespaces fail, the GPU stays visible, models load at full speed |
| Model-written code (`bench/sandbox.py`) | `systemd-run --user --scope` (memory 6 GB, 4 CPUs, 512 tasks, no swap) around `bwrap --unshare-all --cap-drop ALL`: no network, read-only `/usr` and `/etc`, `$HOME` not mounted, a throwaway work dir, wall-clock kill | `bench/escape_test.py`: 8/8 attacks blocked (write `$HOME`, read `~/.ssh`, internet, localhost:8080, write `/usr`, fork bomb, 20 GB allocation, timeout) |
| Pi agent (`bench/piproxy.py` + sandbox) | Pi and all its tool calls run in the code sandbox. Network goes only through socat to the proxy socket. | Probes from inside: unload API 403, other model 403, internet blocked, API key absent |
| Toolchains inside the sandbox | cargo (offline), `x86_64-unknown-none`, g++ with ASan/UBSan/TSan, QEMU with KVM, headless Firefox (external fetches blocked) | Probe builds and a render passed |

**Known gap:** network egress of llama-swap itself isn't blocked. `IPAddressDeny` needs root, and the user service ignores it. Models load with `--offline`, so nothing should connect. A root-level nftables rule for your UID would close the gap.

## Categories

| # | Category | Incumbent | Challengers | Status |
| --- | --- | --- | --- | --- |
| 1 | planner (reasoning) | Qwen4-35B-A3B UD-Q4_K_XL | Qwen4 GSQ-RCO Q4_K_S, Swift-Qwen4, Inkling-2-Mini, Gemma 4 26B A4B, Ornith 1.5 | **qwen4-35b-a3b (UD)** |
| 2 | coder (OS/kernel, Rust/C++) | — | Flint-v1.1, Inkling-2-Mini (UD vs GSQ-RCO), Ornith 1.5, Swift-Qwen4, Qwen4-35B-A3B UD | **inkling-2-mini-gsq** |
| 3 | analyst (system design) | Qwen4 (alias) | Swift-Qwen4, Ternary Bonsai 2.5 27B | **qwen4-35b-a3b** |
| 4 | reviewer | GPT-OSS 20B | Gemma 4 26B A4B all on GPU, Muse-Glimmer-30B, Inkling-2-Mini (UD vs GSQ-RCO), Ternary Bonsai 2.5 | **inkling-2-mini (UD)** |
| 5 | ui (new: your shell + blog briefs) | — | Qwen4, Swift-Qwen4, Gemma 4 26B A4B, Muse-Glimmer-30B, Inkling-2-Mini, Ornith 1.5 | **inkling-2-mini (UD)** |
| 6 | fast / docs / vision | Gemma 4 12B | Gemma 4 E2B; LFM2.5-24B-A2B, Ternary Bonsai (docs only); Nanbeige dropped | **gemma-4-12b** |
| 7 | extraction | Gemma 4 12B | LFM2.5-24B-A2B, Gemma 4 E2B, Nanbeige4.3-3B | **gemma-4-12b** |

---

## 0. Pipeline smoke test (2026-12-17)

The three live models ran 3 tasks once each: an exact-answer task, a rubric task, and a Rust check in the sandbox. Context 32K, effort low.

| Model | Score | Exact | Tests | Bad | Gen tok/s | VRAM peak MiB |
| --- | --- | --- | --- | --- | --- | --- |
| gpt-oss-20b | 94.4 | 1/1 | 1/1 | 0/3 | 219.1 | 12742 |
| qwen4-35b-a3b | 88.9 | 1/1 | 1/1 | 0/3 | 70.5 | 12776 |
| gemma-4-12b | 61.1 | 0/1 | 1/1 | 1/3 | 178.3 | 12742* |

\*Measured before the per-model unload was added: this peak includes the previous model.

- The whole pipeline works: fit, run, auto-grading, the sandboxed cargo test, blind packs, judging and the report.
- Gemma 4 12B used up all 4096 tokens on a trivial counting question and never gave a `FINAL:` line. Watch for this in the fast and extraction categories.
- One judged answer (gpt-oss) claimed that ticket locks hand the cache line to exactly one waiter. That's false: every waiter spins on `now_serving`.

## 1. planner (reasoning)

Tasks: `bench/tasks/planner.yaml`, 20 in total.
- 8 exact answers: 2-worker scheduling, cache simulation, x86_64 paging, buddy allocator, C++ litmus tests, rate-monotonic response time, a liars puzzle, bit counting.
- 12 OS, kernel and system plans: frame allocator, async runtime, journaling, RISC-V port, SMP bring-up, capability IPC, C++→Rust migration, MPMC queue, TCP/IP stack, p99 latency hunt, crash-safe KV store, Wayland shell.

Settings: context 65536, max_tokens 32768, effort high, 2 repeats.

### Candidates

| Model | Repo:tag | Size | Fit | Notes |
| --- | --- | --- | --- | --- |
| qwen4-35b-a3b (incumbent) | unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL | 36.2 GB | 13.4 GB, n-cpu-moe 25 | |
| qwen4-35b-a3b-gsq | ISTA-DASLab/Qwen4-35B-A3B-GSQ-RCO-GGUF Q4_K_S + BF16 n-gram | 20.9 + 41.0 GB | 14.4 GB, n-cpu-moe 17 | `-m` + `--ple` |
| swift-qwen4-35b-a3b | ukisai/Swift-Qwen4-35B-A3B-GGUF:Q4_K_M | 35.2 GB | 14.6 GB, n-cpu-moe 21 | |
| inkling-2-mini | unsloth/Inkling-2-Mini-GGUF:UD-Q3_K_XL | 13.6 GB | 14.4 GB, all on GPU | |
| gemma-4-26b-a4b | unsloth/gemma-4-26B-A4B-it-GGUF:UD-Q4_K_XL | 17.0 GB | 14.3 GB, n-cpu-moe 10 | |
| ornith-1.5-35b-a3b | ornith-ai/Ornith-1.5-35B-A3B-GGUF:Q4_K_M | 21.7 GB | 14.1 GB, n-cpu-moe 18 | |

### Results
Run `bench/results/20261218-planner-all`: 6 models × 20 tasks × 2 repeats = 240 answers. Claude scored the 12 plan tasks blind against their rubrics (0–2 per item). The 8 exact tasks are graded automatically. Full tables: `report.md` in the run folder.

| Rank | Model | Score | Exact tasks | Plan tasks | Bad answers | Total run time | Gen tok/s (64K) | Worst task |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | qwen4-35b-a3b-gsq | 86.9 ± 14.6 | 100.0 | 79.8 | 1/40 (1 timeout) | 99 min | 85 | kv-store 46 (one empty answer) |
| 2 | qwen4-35b-a3b (UD) | 86.7 ± 13.9 | 93.8 | 83.5 | 0/40 | 58 min | 67 | cache 50 |
| 3 | inkling-2-mini | 80.6 ± 26.5 | 87.5 | 78.0 | 1/40 | 117 min | 71 | rta 0, smp 29 |
| 4 | swift-qwen4-35b-a3b | 74.6 ± 23.3 | 93.8 | 64.7 | 4/40 (timeouts) | 182 min | 75 | smp 33 |
| 5 | gemma-4-26b-a4b | 69.2 ± 22.4 | 87.5 | 60.2 | 2/40 | 55 min | 64 | async-runtime 33 |
| 6 | ornith-1.5-35b-a3b | 59.0 ± 26.7 | 75.0 | 48.2 | 3/40 (one context overflow) | 42 min | 88 | async-runtime 0 |

Observations:
- The two Qwen4 builds are tied on quality. UD writes the best plans (83.5) and never failed. GSQ is perfect on exact tasks and about 25% faster per token, but it thinks longer, so the whole run took 70% more time.
- Inkling-2-mini writes some of the strongest plans (journaling 96, kv-store 96), but it is uneven (riscv 50, smp 29) and verbose: median 11.4K output tokens, 145 s per answer.
- Swift lost 10% of its answers to timeouts and its plans are weaker than the base model's.
- Gemma and Ornith are fast but their plans are shallow. Ornith often answers in a few lines and overflowed the 64K context once.

### Decision
**Winner: qwen4-35b-a3b (UD-Q4_K_XL), chosen 2026-12-18.** It is still the planner role, and analyst stays an alias of it.
- It ties GSQ on quality, writes the best plans, never failed, finishes runs in about half the time, and needs no extra 41 GB n-gram file.
- No model files were deleted yet. The other five planner models are still needed by later categories (coder, reviewer, ui, and the 256K speed test). Each is removed once the last category that uses it is decided.

### Speed at 256K context, MTP off vs on (2026-12-18)
Qwen4 family at ctx 262144. MTP uses `--spec-type draft-mtp`. Generation speed in tok/s, measured at three prompt depths. Accept = accepted draft tokens / drafted tokens, summed over the three depths.

| Model | n-cpu-moe off / on | 873 tok | 13.7K tok | 157K tok | Accept |
| --- | --- | --- | --- | --- | --- |
| qwen4-35b-a3b (UD) | 29 / 31 | 55.2 / 61.1 | 63.4 / 59.1 | 60.7 / 72.6 | 53 % |
| qwen4-35b-a3b-gsq | 25 / 27 | 76.4 / 73.8 | 74.3 / 82.7 | 69.7 / 76.5 | 54 % |
| swift-qwen4-35b-a3b | 27 / 31 | 68.9 / 60.9 | 67.6 / 73.2 | 63.9 / 56.6 | 48 % |

- All three fit at 256K, but only with more MoE experts on the CPU than at 64K. The first fit attempt ran out of memory, and the fit retried with a higher n-cpu-moe.
- MTP accepts only about half its drafts. Its draft head also takes VRAM, which pushes 2–4 more expert layers to the CPU. The net gain ranges from −11 % to +20 % and is not consistent.
- Prefill is 700–1000 tok/s at depth, so a full 157K prompt takes about 3–4 minutes.
- Verdict: MTP is not worth enabling on 16 GB at long context. Reports of ~120 tok/s come from GPUs with enough VRAM to keep every expert on the GPU.

## 2. coder (OS/kernel, Rust/C++)

Tasks: `bench/tasks/coder.yaml`, 18 in total, each graded by tests in the sandbox. Fixtures are in `bench/fixtures/coder/`; references are in `bench/keys/coder/`, which is never mounted for models.
- Every task has visible tests plus hidden tests. Hidden tests are removed from the model's copy and run only at grading.
- `bench/keys/verify_coder.py` checks every task through the real grading path: the stub must fail and the reference must pass. All 18 pass that check. Prompts are about 0.7–2K tokens, against a budget of 8K.
- Score: tests 70 %, rubric 30 %.

| Lang | Tasks |
| --- | --- |
| Rust (9) | SPSC lock-free ring · bitmap frame allocator (16 GiB alloc-all must stay fast) · x86_64 page-table walker (huge pages, PAT trap) · ELF64 parser (vs `readelf`, mutation fuzz, no panics) · slab allocator · futex mutex via raw `syscall` asm (CPU-time test catches spinning) · VMA manager (random ops vs page model) · GPT reader (CRC32, backup header) · **no_std kernel booted in QEMU**: serial, IDT, int3 handler asm stub, register-preservation probe |
| C++ (6) | epoch-based reclamation (Treiber stack under ASan, grace-period test) · intrusive list (polymorphic types under UBSan) · fixed pool (odd sizes, misalignment traps) · MPMC queue (TSan, capacity-1 trap that breaks plain Vyukov) · mmap file (fd/mapping leak checks) · timer wheel (2^40 jump, 1M timers, random ops vs model) |
| C (3) | buddy allocator · ticket spinlock (failed trylock must not take a ticket; wrap-around) · freestanding `ksnprintf` (differential vs libc, no libc symbols) |

Pi check: gpt-oss-20b solved the ticket lock in 15 s (14 tool calls, peak prompt 5.1K tokens), hidden tests included.

Settings: context 65536, max_tokens 32768, effort high, 1 repeat (your decision, to keep the run near one day). Each answer takes about 10 minutes, because the model edits files and runs tests in a loop.

Candidates: flint-v1.1, inkling-2-mini, inkling-2-mini-gsq, ornith-1.5-35b-a3b, swift-qwen4-35b-a3b, qwen4-35b-a3b (the planner winner, added later; it runs last).

Note: Devstral Small 2 was dropped. It is a dense 24B model, so its weights plus a 64K context do not fit in 16 GB, and it generated only 6 tok/s.

### Results
Run `bench/results/20261218-coder-all`: 6 models × 18 tasks × 1 repeat = 108 answers. It was merged from five partial runs (the original run, flint's rest, inkling-2-mini, the last three models after the proxy fix, and UD). Claude scored the rubric part blind (0–2 per item); tests were graded by the harness. Full tables: `report.md` in the run folder.

| Rank | Model | Score | Tests passed | Bad answers | Total run time | Median s / task | Median out tok | Gen tok/s (64K) | Worst task |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | inkling-2-mini-gsq | 82.5 ± 33.8 | 15/18 | 2/18 | 109 min | 231 | 23.7K | 118 | kernel-int3 0, ksnprintf 0 |
| 2 | swift-qwen4-35b-a3b | 80.3 ± 31.9 | 14/18 | 0/18 | 65 min | 145 | 10.1K | 77 | futex-mutex 20, ticket-lock 20, mpmc 20 |
| 3 | qwen4-35b-a3b (UD) | 77.5 ± 38.1 | 14/18 | 3/18 | 99 min | 257 | 18.2K | 74 | kernel-int3 0, ebr 0, mpmc 0 |
| 4 | flint-v1.1 | 71.4 ± 38.0 | 13/18 | 5/18 | 220 min | 541 | 40.7K | 81 | kernel-int3 0, intrusive-list 0, mpmc 0 |
| 5 | inkling-2-mini | 68.1 ± 42.9 | 12/18 | 4/18 | 118 min | 321 | 25.6K | 82 | kernel-int3 0, ebr 0, buddy 0, ksnprintf 0 |
| 6 | ornith-1.5-35b-a3b | 54.2 ± 39.9 | 9/18 | 4/18 | 127 min | 218 | 18.3K | 100 | futex-mutex 0 |

Observations:
- The top three are within 5 points, and with 1 repeat that gap is inside the noise. The models fail on different tasks.
- Inkling-2-mini-gsq is the strongest on concurrency. It is the only model that passed the MPMC queue (95), and it also passed EBR, buddy, futex and ticket lock. It failed the bare-metal tasks: the QEMU int3 kernel, `ksnprintf` and the VMA manager (hidden random-ops test).
- Swift is the opposite. It was the only model to pass the QEMU kernel (int3) and `ksnprintf`, and one of two to pass the VMA manager. It failed the futex mutex, ticket lock, MPMC and intrusive list. It never produced a bad answer and finished the whole run in 65 minutes, the fastest by far.
- Qwen4 UD (the planner) passed the VMA manager and most allocator and lock tasks. It failed int3, EBR and MPMC. It has the lowest generation speed of the six.
- Rubric notes: weak answers skipped overflow checks (ELF offsets, VMA length rounding) or used linear page searches where O(1) lookup was asked for (slab). One slab answer kept free-list slots of pages already returned to the page source (use-after-free); the tests did not catch it.
- Flint thinks the longest (median 40.7K output tokens, 9 minutes per task) without scoring higher. Inkling-2-mini (UD) is clearly behind its GSQ build. Ornith is last on both tests and rubric.

### Decision
**Winner: inkling-2-mini-gsq, chosen 2026-12-18.**
- It has the best score, the most tests passed, and the fastest generation (118 tok/s at 64K). It is the strongest model on concurrency tasks.
- Known weakness: bare-metal work (the QEMU int3 kernel, freestanding `ksnprintf`) and the VMA manager. Check its output closely on those kinds of tasks, or ask swift-qwen4 for a second attempt.
- Deleted: flint-v1.1 (25.1 GB). Kept: inkling-2-mini (reviewer, ui), ornith-1.5-35b-a3b (ui), swift-qwen4-35b-a3b (analyst, ui) and qwen4-35b-a3b (planner). Each is removed once the last category that uses it is decided.
- The coder bench entries were removed from llama-swap. The winner is recorded in `bench/state/winners.json`.

## 3. analyst (system design)

Tasks: `bench/tasks/analyst.yaml`, 12 system-design tasks. Each answer is judged blind against a 6-item rubric (0–2 per item).
- Each prompt contains facts that rule out the obvious design: the hidden constraints. The first rubric items check that the answer notices and acts on them. The rest judge depth.
- Examples: a 50 ms write budget below the cross-region round trip (geo cart), 1.55 PB of raw telemetry against 184 TB of disk, a single loader thread defeating NUMA first-touch, two of three Raft nodes in one zone.
- Topics: microkernel IPC, log-structured file system on zoned NVMe, NUMA allocator, Raft failure-mode analysis, telemetry pipeline, PREEMPT_RT robot controller, geo-replicated cart (CRDTs), buffer pool vs mmap, async runtime head-of-line blocking, OTA updates, erasure-coded object store, plugin sandbox.
- Task review (local panel): gpt-oss-20b and qwen4-35b-a3b checked the rubrics and arithmetic. Accepted: revocation of a capability in flight (an-01), several segments per zone (an-02), fleet version skew (an-10), re-protection headroom with only 3 nodes (an-05). Claude also corrected the URE item (an-11). Rejected as out of scope for a 6-item rubric: per-CPU IPC paths, ZNS read path, pre-faulting for mmap.

Settings: context 65536, max_tokens 32768, effort high, 2 repeats.

Candidates: qwen4-35b-a3b (incumbent, the planner), swift-qwen4-35b-a3b, ternary-bonsai-2.5-27b.

Note: Qwen3.8-27B (UD-Q3_K_XL) was dropped before it ran. It is dense, so it generated only 20.9 tok/s at 64K, about 3.5× slower than the others.

Fit at 64K:

| Model | VRAM peak | n-cpu-moe | Prompt tok/s | Gen tok/s |
| --- | --- | --- | --- | --- |
| swift-qwen4-35b-a3b | 14365 MiB | 21 | 1210 | 75.6 |
| qwen4-35b-a3b (UD) | 14196 MiB | 23 | 1083 | 72.0 |
| ternary-bonsai-2.5-27b | 11559 MiB | — (dense) | 1796 | 60.8 |

### Results (run 20261219-analyst-all, judged blind by Claude)

The run merges two result folders: qwen4 from `20261218-2336-analyst-all`, and swift and bonsai from `20261219-0025-analyst-rest`. Scores are rubric percentages.

| Model | Score (mean ± sd of task means) | Worst task | Bad answers | Median wall s | Median out tok | Gen tok/s | Suite time |
| --- | --- | --- | --- | --- | --- | --- | --- |
| **qwen4-35b-a3b** | **84.7 ± 7.9** | an-08 buffer pool (71) | 0/24 | 46 | 3334 | 73.8 | 47.9 min |
| swift-qwen4-35b-a3b | 72.6 ± 11.0 | an-09 async runtime (58) | 0/24 | 43 | 3249 | 77.4 | 25.9 min |
| ternary-bonsai-2.5-27b | 62.8 ± 21.9 | an-02 LFS (17) | 4/24 | 251 | 19068 | 77.3 | 114 min |

Per task:

| Task | qwen4 | swift | bonsai |
| --- | --- | --- | --- |
| an-01 microkernel IPC | 75 | 71 | 71 |
| an-02 LFS on zoned NVMe | 92 | 62 | 17 |
| an-03 NUMA allocator | 83 | 83 | 75 |
| an-04 Raft failure modes | 92 | 83 | 71 |
| an-05 telemetry pipeline | 83 | 75 | 75 |
| an-06 PREEMPT_RT controller | 100 | 96 | 75 |
| an-07 geo cart | 79 | 71 | 92 |
| an-08 buffer pool vs mmap | 71 | 62 | 42 |
| an-09 async runtime | 79 | 58 | 62 |
| an-10 OTA updates | 88 | 79 | 79 |
| an-11 erasure-coded store | 83 | 58 | 25 |
| an-12 plugin sandbox | 92 | 71 | 71 |

Observations:
- qwen4 has the best score on 11 of 12 tasks and the lowest spread. It usually spotted the hidden constraint: the 50 MB cap forcing chunked deltas, the single NUMA loader, rollback after counter commit, DNS rebinding in the sandbox.
- swift is the fastest suite (26 min) and its answers are the same length as qwen4's, but they are shallower. It loses points on arithmetic (telemetry, erasure) and on revocation and anti-rollback details.
- bonsai thinks very long: median 19K output tokens, and 4 answers hit the 32K limit. Two of those (an-02, an-11) are empty, and one an-02 answer is cut short; these explain its 17 and 25. When it finished, its answers were sometimes the best (geo cart 92). But it is 2.4× slower than qwen4 and unreliable at this token budget.
- Common judging deductions across all models: invented API names (`MADV_NOHEAP`, `MBIND_LOCAL`, 1 MiB huge pages), and false claims that an in-process wasm loop cannot be interrupted (wasmtime epochs can).

### Decision
**Winner: qwen4-35b-a3b, chosen 2026-12-19.** analyst stays an alias of the planner, so nothing changes in the stack. No files were deleted: swift-qwen4 is still needed for ui, and ternary-bonsai for reviewer and fast. The analyst bench entries were removed from llama-swap.

## 4. reviewer (code and design review)

Tasks: `bench/tasks/reviewer.yaml`, 15 tasks with 69 planted defects in total.
- 3 Rust `unsafe`/soundness (raw buffer, once-cell, FFI wrapper), 3 C++ (shared_mutex cache, SPSC ring, worker thread), 1 C++ UB grab-bag, 3 Linux kernel (IRQ/spinlock driver, RCU publish, DMA ring ordering), 1 async Rust (Tokio), 1 Rust locking, 3 designs (Redis lease lock, cache invalidation, payment idempotency).
- Every task also contains correct code that looks suspicious (relaxed counters, approximate sizes, correct bounds checks), to catch false positives.
- Score per answer: F1 of planted defects found (1 each, only if correctly explained) against false positives (claims that are not real bugs). Real bugs that are not in the list are not false positives.
- Task review (local panel). Accepted from qwen4: an `add_child` snippet in rv-15 so the Arc cycle is visible, a note in rv-07 that `inflight` is decremented elsewhere, clearer wording of the cancel-safety defect in rv-13. Rejected from gpt-oss-20b: "`*ptr = v` does not drop" (it does), "pop leaks in the C++ ring" (copy-assignment leaves the object to the array), and a misread of rv-14. Known real but unlisted bugs: rv-06 has no exception boundary, and rv-07 returns IRQ_HANDLED instead of IRQ_NONE on allocation failure.

Settings: context 65536, max_tokens 32768, effort high, 2 repeats.

Candidates: gpt-oss-20b (incumbent), gemma-4-26b-a4b-gpu (UD-Q3_K_XL, all layers on GPU), muse-glimmer-30b (UD-Q3_K_XL, dense, q8_0 KV cache on your request), inkling-2-mini (UD), inkling-2-mini-gsq, ternary-bonsai-2.5-27b.

Fit at 64K (all six fully on GPU, no CPU offload):

| Model | VRAM peak | Prompt tok/s | Gen tok/s |
| --- | --- | --- | --- |
| gpt-oss-20b | 12996 MiB | 7680 | 144.9 |
| inkling-2-mini-gsq | 12598 MiB | 1777 | 100.0 |
| gemma-4-26b-a4b-gpu | 14272 MiB | 4389 | 97.8 |
| inkling-2-mini (UD) | 14422 MiB | 1688 | 73.3 |
| ternary-bonsai-2.5-27b | 11560 MiB | 1791 | 60.6 |
| muse-glimmer-30b (q8_0 KV) | 13317 MiB | 1711 | 49.4 |

### Results (run 20261219-0345-reviewer-all, judged blind by Claude)

The run took 03:46–08:50. Scores are per-task F1 percentages (planted defects found against false positives), averaged per model. "Defects" counts all 69 planted defects × 2 repeats = 138.

| Model | Score (mean ± sd of task means) | Worst task | Defects found | False positives | Bad answers | Median wall s | Median out tok | Gen tok/s | Suite time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **inkling-2-mini (UD)** | **97.6 ± 4.4** | rv-11 cache (86) | 134/138 (97 %) | 2 | 0/30 | 162 | 13146 | 84.1 | 96.7 min |
| inkling-2-mini-gsq | 95.6 ± 6.0 | rv-02 once-cell (80) | 130/138 (94 %) | 2 | 0/30 | 88 | 10686 | 122.2 | 47.8 min |
| gemma-4-26b-a4b-gpu | 87.3 ± 9.3 | rv-05 SPSC (62) | 111/138 (80 %) | 2 | 0/30 | 30 | 4376 | 150.1 | 18.3 min |
| muse-glimmer-30b | 86.1 ± 13.9 | rv-05 SPSC (54) | 118/138 (86 %) | 15 | 0/30 | 78 | 4353 | 56.0 | 43.5 min |
| ternary-bonsai-2.5-27b | 83.9 ± 16.8 | rv-05 SPSC (29) | 113/138 (82 %) | 10 | 1/30 | 136 | 10778 | 79.8 | 79.9 min |
| gpt-oss-20b (incumbent) | 74.9 ± 13.7 | rv-11 cache (53) | 103/138 (75 %) | 28 | 0/30 | 29 | 5996 | 211.3 | 16.8 min |

Per task:

| Task | gpt-oss | gemma-26b | muse | inkling UD | inkling gsq | bonsai |
| --- | --- | --- | --- | --- | --- | --- |
| rv-01 Rust raw buffer | 74 | 89 | 70 | 100 | 94 | 80 |
| rv-02 Rust once-cell | 62 | 80 | 62 | 100 | 80 | 73 |
| rv-03 Rust FFI | 84 | 82 | 82 | 100 | 94 | 90 |
| rv-04 C++ cache | 85 | 100 | 100 | 100 | 100 | 100 |
| rv-05 C++ SPSC ring | 57 | 62 | 54 | 94 | 94 | 29 |
| rv-06 C++ worker | 74 | 89 | 85 | 89 | 89 | 94 |
| rv-07 kernel IRQ lock | 67 | 88 | 89 | 100 | 100 | 82 |
| rv-08 kernel RCU | 94 | 100 | 100 | 100 | 100 | 90 |
| rv-09 kernel DMA ring | 80 | 82 | 89 | 100 | 100 | 80 |
| rv-10 lease lock | 57 | 86 | 94 | 100 | 100 | 76 |
| rv-11 cache invalidation | 53 | 86 | 80 | 86 | 86 | 93 |
| rv-12 idempotency | 75 | 94 | 100 | 100 | 100 | 88 |
| rv-13 async Rust | 70 | 94 | 90 | 100 | 100 | 89 |
| rv-14 C++ UB | 100 | 95 | 95 | 100 | 100 | 100 |
| rv-15 Rust bank | 90 | 82 | 100 | 95 | 95 | 95 |

Observations:
- The two Inkling-2-Mini quants are clearly ahead: they found 94–97 % of the defects with only 2 false positives each. They were the only models to explain the SPSC ring's memory-ordering defects reliably (rv-05) and to get every kernel task fully right. GSQ is 2 points behind UD but finishes the suite in half the time (48 vs 97 min) and is the current coder.
- gpt-oss-20b, the incumbent reviewer, is last. It is the fastest (17 min), but it misses the subtle defects (fencing tokens, async failover, cancel-safety) and it makes the most false claims: 28, for example invented kernel API rules and "deadlocks" that cannot happen.
- gemma-4-26b is very precise (2 false positives) and fast (18 min), but it misses more: it finds 80 % of the defects.
- muse finds more than gemma (86 %) but makes 15 false claims. bonsai is uneven: it scored 29 on the SPSC ring, and one answer was empty after hitting the token limit.
- rv-11 (cache invalidation) was the hardest task: only one answer in 72 described the classic race where a reader fetches the old row before the write commits and stores it after the invalidation. Most answers explained the replica-lag variant instead.
- Common false positives: claiming that `total()` can deadlock with `transfer()` (it holds one lock at a time), that `dma_alloc_coherent` memory is not zeroed, that a sequential `JoinHandle` await serialises the spawned tasks, and that Redis's lazy expiry lets an expired key block `SET NX`.

Status: judged; **inkling-2-mini (UD) leads, inkling-2-mini-gsq a close second.** Waiting for your pick. Nothing was deleted.

### Decision
**Winner: inkling-2-mini (UD-Q3_K_XL), chosen 2026-12-22.** It replaces gpt-oss-20b as the reviewer and also serves ui, so one model file covers both roles.

## 5. ui (tasteful design)

Tasks: `bench/tasks/ui.yaml`, your two briefs (`bench/fixtures/ui/*/BRIEF.md`).
1. **ui-shell — "Horologium"**: a dark-locked, wallpaper-reactive, horological clay-gothic Wayland shell preview. Neumorphism and Caelestia Shell inspired, with steampunk touches. HTML, CSS and JS. The palette must come from the wallpaper's pixels at runtime.
   - Rendered at 1920×1080 once per wallpaper, with the clock frozen by `?wall=N&time=HH:MM`.
   - Wallpapers are 3 drawn at random from `~/Pictures/Wallpapers`: Wallpaper030 (neon city), Wallpaper022 (bright pink and teal illustration; stress test for dark-lock), Wallpaper024 (worn cards). Cropped to 1920×1080.
2. **ui-blog — "Field Notes from the Interior"**: a personal blog about finding oneself and mapping inner chaos. Home and post pages, using the provided copy. Full-page shots at 1440 and 390 px.

How it runs:
- Pi with a shell and file editing. `./preview.sh` gives the model the same screenshots the judge sees; vision models can look at them.
- Fonts: bundled OFL fonts (Cinzel, Cormorant Garamond, Fraunces, IM Fell English, UnifrakturMaguntia) plus the system fonts, including Material Symbols Rounded.
- Renderer: `bench/render.py`. It serves the page over HTTP inside the sandbox, because Firefox taints the canvas for file:// pages, and drives headless Firefox through Marionette. Mobile shots use a 390 px iframe viewport, because Firefox's minimum window width is about 500 px.
- Score: blind judged rubric 85 % (8 items per brief, anchored 0/1/2) plus 15 % auto checks (every shot rendered, no horizontal overflow, no external resources).
- 3 repeats.

Settings: context 65536, max_tokens 32768, effort medium, 3 repeats.

Fit at 64K (09:09):

| Model | VRAM peak | n-cpu-moe | Prompt tok/s | Gen tok/s |
| --- | --- | --- | --- | --- |
| ornith-1.5-35b-a3b | 13784 MiB | 18 | 1191 | 88.3 |
| swift-qwen4-35b-a3b | 14348 MiB | 21 | 1172 | 75.5 |
| inkling-2-mini (UD) | 14412 MiB | — | 1683 | 72.6 |
| qwen4-35b-a3b (UD) | 14196 MiB | 23 | 1070 | 72.0 |
| gemma-4-26b-a4b | 14028 MiB | 10 | 1920 | 64.7 |
| muse-glimmer-30b (q8_0 KV) | 13300 MiB | — (dense) | 1712 | 49.3 |

Status: run `ui-all` finished (6 models × 2 tasks × 3 repeats = 36 answers). Judged blind by Claude on 2026-12-22 from the screenshots; full tables in `report.md` in the run folder.

### Results (run 20261219-0909-ui-all)

| Model | Score | ui-shell | ui-blog | Answers over the 1800 s deadline | Median wall s | Median out tok |
| --- | --- | --- | --- | --- | --- | --- |
| swift-qwen4-35b-a3b | 88.5 ± 0.9 | 89 | 88 | 1/6 | 808 | 39.6K |
| inkling-2-mini (UD) | 84.1 ± 3.5 | 81 | 88 | 5/6 | 1800 | 122.8K |
| qwen4-35b-a3b | 74.5 ± 18.4 | 56 | 93 | 2/6 | 485 | 33.0K |
| ornith-1.5-35b-a3b | 61.0 ± 8.9 | 52 | 70 | 0/6 | 233 | 19.2K |
| muse-glimmer-30b | 54.8 ± 13.3 | 42 | 68 | 0/6 | 143 | 7.0K |
| gemma-4-26b-a4b | 53.1 ± 22.1 | 31 | 75 | 0/6 | 213 | 14.1K |

Observations:
- The shell brief separates the models. Swift-qwen4 and inkling built complete shells (brass dial with complications, vertical bar, dashboard, notifications, accents that change per wallpaper). Gemma, muse and ornith often showed raw icon-ligature text, missing wallpapers, plain clocks or `NaN` bugs. One qwen4 shell answer produced no `index.html`.
- The blog brief is closer. qwen4 is best there (93): its contour-map pages had the strongest motif and long-form styling. The weaker answers were generic templates, clipped text on mobile, or a broken ordered list.
- Inkling ran into the 30-minute deadline on 5 of 6 answers. Its pages were scored as left at the deadline and still came second. It is the slowest model here by far (median 123K output tokens).
- Judging caveat: the judge pack's screenshot paths contain the model names. Claude judged from copies renamed by answer letter, but the pack itself is not fully blind (fix in `bench.py pack`).

### Decision
**Winner: inkling-2-mini (UD-Q3_K_XL), chosen 2026-12-22.** You picked it before the blind judging; the judging later put swift-qwen4 4.4 points ahead. **Second ui model (ui-2): swift-qwen4-35b-a3b**, added 2026-12-22 on your request: it is kept for the 256K speed tests anyway, so swapping to it costs nothing extra. The ui bench entries were removed from llama-swap. Deleted after judging: gemma-4-26b-a4b (17.0 GB), muse-glimmer-30b (13.4 GB), ornith-1.5-35b-a3b (21.7 GB). swift-qwen4 and qwen4 are kept for the 256K speed categories.

Pipeline check: gpt-oss-20b on ui-blog took 22 s (8 calls, peak 5.8K tokens). All 4 shots rendered, auto checks passed, and the design was plain.

## 6. fast / docs / vision

Tasks: `bench/tasks/fast.yaml`, 15 in total.
- 10 document tasks judged on a rubric: on-call handoff from 7 h of logs, RFC summary (≤ 250 words), code summary, meeting action items, release notes, README, config migration guide, C API reference, PR description, blameless postmortem.
- 5 vision tasks with exact answers: chart p99 lookup, architecture-diagram path, terminal compile error, table count, line-chart restart hour. Text-only models (lfm2.5, bonsai) skip them and are scored over the 10 document tasks.

Settings: context 131072, max_tokens 8192, effort low, 2 repeats.

Candidates: gemma-4-12b (incumbent), gemma-4-e2b, lfm2.5-24b-a2b, ternary-bonsai-2.5-27b. Nanbeige4.3-3b was dropped before its run on 2026-12-22: it is a looped model (22 layers run twice, 44 KV caches), so at 128K its KV cache needs about 12.5 GB, it spilled to the CPU and generated 5.8 tok/s.

### Results (run 20261222-1436-fast-all-merged, judged blind by Claude)

The run merges `20261222-1436-fast-all` (the first three models; stopped when it reached nanbeige) and `20261222-1451-fast-bonsai`.

| Model | Score (all tasks) | Docs (10) | Vision (5) | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | Suite time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **gemma-4-12b** | **91.7 ± 9.6** (n=15) | 87.7 | 10/10 | 0/30 | 3 | 431 | 179 | 10766 | 2.7 min |
| ternary-bonsai-2.5-27b | 92.1 ± 16.0 (n=10) | 92.1 | text only | 2/20 (token limit) | 65 | 5047 | 80 | 14498 | 26.6 min |
| lfm2.5-24b-a2b | 77.5 ± 17.7 (n=10) | 77.5 | text only | 1/20 (token limit) | 29 | 7634 | 276 | 13627 | 9.5 min |
| gemma-4-e2b | 67.5 ± 24.4 (n=15) | 72.1 | 6/10 | 0/30 | 3 | 496 | 207 | 5670 | 2.1 min |

Per task:

| Task | gemma-12b | gemma-e2b | lfm2.5 | bonsai |
| --- | --- | --- | --- | --- |
| fa-01 log handoff | 67 | 46 | 29 | 92 |
| fa-02 RFC summary | 79 | 75 | 83 | 46 |
| fa-03 code summary | 83 | 67 | 83 | 100 |
| fa-04 meeting actions | 92 | 88 | 75 | 100 |
| fa-05 release notes | 100 | 75 | 100 | 100 |
| fa-06 README | 88 | 83 | 75 | 100 |
| fa-07 migration guide | 100 | 71 | 75 | 100 |
| fa-08 API reference | 88 | 71 | 79 | 100 |
| fa-09 PR description | 88 | 54 | 88 | 96 |
| fa-10 postmortem | 92 | 83 | 88 | 88 |
| fa-11..15 vision | 100 each | 50, 50, 0, 100, 100 | — | — |

Observations:
- gemma-4-12b is the all-rounder: 10/10 vision answers, no bad answers, and a whole 30-answer suite in under 3 minutes (median 3 s per answer). Its weak spot is the log handoff: it called the resolved OOM "still restarting" and dismissed the expiring TLS certificate as noise.
- bonsai writes the best documents (92.1 on docs, 4.4 points above gemma-12b): it was the only model to get the log handoff right, and its API reference, README and migration guide were flawless. But it is text only, thinks ~5K tokens per answer (65 s median, 20× gemma's wall time), and 2 answers hit the 8K token cap (one RFC summary was empty, hence its 46).
- lfm2.5 generates fastest (276 tok/s) but always reasons, so it is still 10× slower than gemma per answer. It invented incidents in the log handoff (an OOM on db-1, a 31,000-job backlog) and reversed the on-call swap in the meeting notes.
- gemma-4-e2b is fast and tiny (5.7 GB) but misreads images (terminal error 0/2, chart and diagram 1/2) and drops whole changes in summaries (it missed the atomic-write change in the PR diff).
- Common errors: migration guides that added `weight: 2` or `zstd` to the converted file, RFC summaries over the 250-word limit, and invented return codes in the API reference (`RL_ENOMEM` from `rl_reconfigure`).

### Decision
**Winner: gemma-4-12b (incumbent), chosen 2026-12-22.** Nothing changes in the stack for fast/docs/vision.
- Overall scores are 0.4 apart (inside the 3-point band, so the faster model wins). On the 10 document tasks alone bonsai is 4.4 points ahead, which is outside the band.
- gemma-12b still wins the role: it is the only candidate with working vision, it is 20× faster per answer (3 s vs 65 s median), and it never failed. "fast" is the role's point: the phase 1 plan set a fast budget of ≤ 45 s per call, and bonsai's median is 65 s.
- ternary-bonsai is the better writer for long documents where quality matters more than speed (postmortems, API docs). On your request (2026-12-22) it is live as the `docs` role; gemma-12b keeps `fast` and `vision`.

## 7. extraction (graph memory, D7)

Tasks: `bench/tasks/extraction.yaml`, 12 passages (acquisition, security advisory, dependencies, people, incident, research, supply chain, open source, funding, cloud region, a denial, a vulnerability chain). Each answer is JSON with fixed entity and relation types, graded automatically: entity + relation F1 against gold labels (accents folded). No judging needed.

Settings: context 32768, max_tokens 8192, effort low, 2 repeats. Candidates: gemma-4-12b (incumbent), lfm2.5-24b-a2b, gemma-4-e2b, nanbeige4.3-3b (fits on the GPU at 32K).

### Results (run 20261222-1519-extraction-all, auto-graded)

| Model | F1 score (mean ± sd) | Precision | Recall | Worst task | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | Suite time |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **gemma-4-12b** | **98.1 ± 2.0** | 0.99 | 0.97 | ex-02 advisory (95) | 0/24 | 2 | 531 | 271 | 9469 | 1.0 min |
| lfm2.5-24b-a2b | 89.5 ± 10.3 | 0.94 | 0.86 | ex-10 cloud region (59) | 0/24 | 17 | 4940 | 286 | 11971 | 7.0 min |
| nanbeige4.3-3b | 86.9 ± 14.6 | 0.92 | 0.90 | ex-05 incident (50) | 1/24 (token limit) | 38 | 3292 | 88 | 7908 | 17.4 min |
| gemma-4-e2b | 73.4 ± 17.9 | 0.85 | 0.76 | ex-03 dependencies (33) | 0/24 | 3 | 515 | 213 | 4858 | 1.1 min |

Observations:
- gemma-4-12b is best on 10 of 12 passages, never below 95, and the fastest (2 s per passage, the whole suite in 1 minute). It answers directly without long reasoning.
- lfm2.5 and nanbeige both reason for thousands of tokens per passage and still score 9–11 points lower; nanbeige is the best on the two hardest passages (denial 100, vulnerability chain 100) but collapses on the incident (50, one answer hit the token cap).
- gemma-4-e2b is as fast as gemma-12b but misses a quarter of the gold facts (recall 0.76).

### Decision
**Winner: gemma-4-12b (incumbent), 2026-12-22.** Clear win on quality and speed. Added the alias `extraction` to its live entry and an `extraction` role in the MCP bridge.

---

## 8. Qwen4 speed (VoltaXceed plan, Tracks A and B)

Short version of the VoltaXceed results: `docs/voltaxceed-benchmark.md`.

Plan: `ext/plan.md`. Script: `bench/spec_sweep.py`. It starts `llama-server` directly on port 8091 with the live Qwen4 flags (128K context, q8_0 KV) and runs 7 greedy prompts: 2 code, 2 JSON, 2 prose, and a 16K-token code continuation. Each prompt gets 256 tokens, thinking off, best of 2 after a warm-up.

### A1: MTP draft length (2026-12-22)

Run `results/20261222-1729-spec-a1`, controls in `results/20261222-1729-spec-a1-control`. MTP needs about 1 GB of VRAM, so it runs with 27 CPU expert layers instead of the live 25.

| Config | CPU expert layers | VRAM MiB | code | code | json | json | prose | prose | code 16K | Accept % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| no spec (live) | 25 | 14271 | 70.9 | 71.0 | 71.1 | 72.5 | 72.4 | 72.6 | 71.0 | — |
| no spec | 27 | 13147 | 67.6 | 67.8 | 67.9 | 67.8 | 67.9 | 67.7 | 66.5 | — |
| MTP n-max 3 | 27 | 14219 | 108.3 | 112.6 | 113.3 | 112.8 | 67.5 | 63.4 | 92.6 | 66 |
| MTP n-max 4 | 27 | 14217 | 105.9 | 119.4 | 118.5 | 123.3 | 68.6 | 51.6 | 99.7 | 58 |
| MTP n-max 6 | 27 | 14223 | 102.2 | 118.6 | 117.8 | 128.3 | 57.1 | 42.9 | 87.3 | 46 |
| MTP n-max 8 | 27 | 14227 | 97.6 | 108.5 | 124.0 | 134.4 | 46.7 | 43.1 | 81.6 | 40 |

Decode tok/s. Accept % = accepted drafts / drafted tokens over all 7 prompts.

- **Best setting:** n-max 4. Against the live config it gives 1.5–1.7× on code and JSON and 1.4× on the 16K code prompt. On prose it is 5–29 % slower, because more than half of the drafts are rejected. n-max 3 is the safer choice for mixed or prose-heavy work (prose −7 % to −13 %). Longer drafts help only JSON.
- **Planner caveat:** the planner role is mostly prose and thinking tokens, so MTP would slow it down. It pays off for code and structured-output work.

#### Lossless check: the plan's gate cannot be met in llama.cpp

- **Plain decoding is deterministic** for a fixed setup. Two server runs at 27 layers gave 7/7 identical outputs, and so did two MTP n-max 3 runs.
- **llama.cpp is not bit-exact across setups.** Moving 2 expert layers from GPU to CPU (25 to 27) changed 4 of 7 outputs with no speculation. Each flip was at a near-tie (top-2 probabilities 0.38/0.28, 0.31/0.28, 0.29/0.27, 0.118/0.111). Re-reading the same prefix in one prefill instead of step by step also flips near-ties.
- **MTP vs no-spec at the same split:** 6 of 7 outputs diverge, mid-answer, at plausible alternatives. When the base model re-reads MTP's exact text:
  - 3 of 6 divergences are its own top choice (a different token split of the same text earlier on);
  - 3 are moderate-margin flips: 0.43/0.29, 0.54/0.36 and 0.69/0.16 (the last at 16K context).
- **Conclusion:** batched verification runs different kernel shapes and MoE routing can flip, so no speculative setup in llama.cpp can promise token-for-token parity. Replace the gate with a quality gate: rerun a planner/coder bench subset with MTP n-max 4 and require scores within noise of the no-spec run. Until that passes, MTP stays off the live Qwen4 entry.

### A2: RadixArk DFlash2 block drafter (2026-12-22)

Drafter: `RadixArk/Qwen4-35B-A3B-Dflash2` (Apache-2.0, 5 layers, block 8, reads target layers 19/23/27/31/35). Converted with `convert_hf_to_gguf.py --target-model-dir`; the target folder holds only the Qwen4 `config.json` and the `tokenizer-compat` files, none of the repo's Python code. Result: `models/manual/qwen4-dflash2/qwen4-dflash2-bf16.gguf` (801 MB). Run `results/20261222-1800-spec-a2`.

| Config | VRAM MiB | code | code | json | json | prose | prose | code 16K | Accept % |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| no spec (27 layers) | 13118 | 67.7 | 67.8 | 67.9 | 67.7 | 67.9 | 67.9 | 66.5 | — |
| DFlash2 n-max 7 | 14086 | 111.1 | 118.9 | 115.1 | 142.4 | 48.0 | 44.4 | 77.3 | 40 |
| DFlash2 n-max 4 | 14088 | 112.2 | 120.9 | 117.5 | 122.2 | 65.0 | 52.1 | 81.7 | 55 |
| MTP n-max 4 (A1) | 14217 | 105.9 | 119.4 | 118.5 | 123.3 | 68.6 | 51.6 | 99.7 | 58 |

- **Gate failed.** DFlash2 ties MTP n-max 4 on short code and JSON, loses at 16K context (82 vs 100) and on prose, and needs an 801 MB extra file. MTP stays the Track A choice.
- **Why it falls short of VoltaXceed's claims:** 27 of 40 layers run their experts on the CPU, so verifying a block of R tokens costs roughly R times the CPU expert work. Rejected drafts are expensive, and the longer the block, the worse prose gets. VoltaXceed's answer is the per-expert placement that B0's planner run points at (94 % of expert hits on the GPU vs about 38 % with whole-layer offload), plus multi-row kernels. That is Track B, not something flags can fix.

### A3 / A4: n-gram drafting and VRAM tuning (2026-12-22)

Two edit prompts were added: return `bench/sandbox.py` (90 lines) with an identifier renamed, or with a comment above each function. Runs `results/20261222-1820-spec-a3a4` (best of 2) and `results/20261222-1840-spec-a3-run1` (first run only).

**Best-of-2 runs are misleading for n-gram drafting.** Its cache sees the previous identical request, so the second run replays the first: 237 tok/s on a Rust prompt with nothing to copy. The table uses the first-run numbers.

| Config | CPU expert layers | code | code | json | json | prose | prose | code 16K | edit | edit | Same as base |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| no spec (live) | 25 | 71.1 | 70.8 | 70.9 | 71.1 | 71.2 | 71.2 | 69.9 | 70.7 | 70.5 | — |
| ngram-mod | 25 | 70.9 | 71.0 | 70.7 | 70.9 | 70.6 | 70.6 | 69.3 | 170.3 | 192.4 | 9/9 |
| MTP n-max 4 + ngram-mod | 27 | 103.8 | 117.0 | 116.3 | 122.0 | 67.6 | 51.1 | 97.8 | 175.5 | 181.1 | 3/9 |
| MTP n-max 4 (best of 2) | 27 | 106.0 | 119.4 | 118.3 | 124.0 | 68.6 | 52.0 | 99.8 | 121.6 | 117.3 | 3/9 |

- **ngram-mod** drafts only when the continuation already appears in the context. It costs nothing elsewhere, speeds edits up 2.4–2.7×, and matched the no-spec output on 9/9 prompts. Within an agent session it also reuses earlier requests, which is the effect that inflated the best-of-2 runs; that is a real gain for agents that re-send similar code.
- **MTP n-max 4 + ngram-mod** is the best Track A combination for code work: about 1.5–1.7× on code and JSON, 2.5× on edits, 1.4× at 16K. Prose is still 5–28 % slower.
- **A4** (`-ub 256`, q8_0 draft KV): peak 15.1 GB at 25 layers, over the 14.8 GB limit, so it fell back to 27 layers with the same speed as plain MTP n-max 4. No gain.

**Track A summary:** the best llama.cpp setup for Qwen4 is `--spec-type draft-mtp,ngram-mod --spec-draft-n-max 4 --n-cpu-moe 27`. It is not live yet. It needs the quality gate (plan 4.0), and it slows prose, which is most of the planner role. For a code- or JSON-heavy alias it is ready to test.

### B1: VoltaXceed CUDA build, probe and kernel check (2026-12-22)

- **Build:** portable kernel pack, `-DCX_CUDA_ARCH=120a-real`, CUDA 13.5 with GCC 16.2.1 (`VX_ALLOW_UNSUPPORTED_COMPILER=ON`). Compiled in 704 s inside bwrap with no network; source read-only, only `build-sm120/` writable.
- **`vx probe`:** RTX 5070 Ti, cc 12.0, 70 SMs, PCIe gen 5 x16, H2D 57.8 GB/s, D2H 56.1 GB/s, mapped round trip p50 1.43 µs. CPU AVX-512 VNNI/BF16, RAM read 55.8 GB/s (8 threads). Its VRAM copy test read 393 GB/s (a second load measured 760 GB/s).
- **`vx gpu-kcheck` on the Qwen4 GGUF:** 0 failures. All quant formats match an FP64 reference to rel L2 ≤ 3.2e-6. sm_120 FP4 block-scale MMA rel L2 ≈ 1e-2, as expected for FP4. Cold-L2 autotune gains 1.0–1.6× per shape.

### B2: VoltaXceed decode with no speculation (2026-12-22)

Setup: `vx serve --draft 0 --no-think --lang-guard off --slots 1 --ctx 131072`, same prompts as the Track A sweep, greedy, 256 tokens, best of 2. The client streams over the OpenAI API. Raw results: `~/Projects/VoltaXceed/build-sm120/run/b2-*.json`.

| Engine / mode | code | code | json | json | prose | prose | code 16K | edit | edit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| llama.cpp, live (25 CPU expert layers) | 71.1 | 70.8 | 70.9 | 71.1 | 71.2 | 71.2 | 69.9 | 70.7 | 70.5 |
| vx `--mode default` | 105.9 | 106.1 | 125.3 | 113.5 | 77.3 | 71.1 | 85.3 | 57.6 | 57.6 |
| vx `--mode reproducible` | 48.5 | 48.7 | 48.5 | 47.9 | 48.9 | 48.7 | 32.6 | 38.4 | 38.5 |

- **`--mode exact` does not start on sm_120:** "exact mode starts only on Exact-verified architectures, currently sm_70". I did not force it with `VX_ALLOW_CROSS_ARCH_EXACT=1`, which is marked unverified.
- **Default mode** is 1.5–1.8× llama.cpp on code and JSON, and 1.2× at 16K. Prose is about equal, and edits (1.1K-token prompts) are 19 % slower. Speed depends on the content because the per-expert cache hits more often on code.
- **Default mode is lossy.** The startup registry lists `s3_tail_skip` (skips low-weight experts), `moe_cpu_act` (q8 CPU activations) and `hc3_expert` as LOSSY, and several Q4_K/Q5_K/Q6_K expert kernels as UNVERIFIED. Outputs are coherent but drift further from llama.cpp than reproducible mode does; on the Rust prompt it picked a different design (`Vec<Option<T>>` vs `VecDeque`). Default mode needs the quality gate before any use.
- **Reproducible mode** (deterministic, no tail skip) is 0.47–0.69× llama.cpp, so it fails the B2 gate (±15 %). The planner kept only 5.9 GB of experts in VRAM, against 9.3 GB in default mode. Its load-time link probe also read H2D at 7.3 GB/s, against 57.8 in `vx probe`. Both point at B5 (planner retune) more than at the kernels.

### B3: VoltaXceed with speculation (2026-12-22)

Same prompts and flags as B2, with `--no-relax`. Speeds are from the first pass of each prompt, so nothing is replayed from an earlier identical request. Scripts and raw results: `~/Projects/VoltaXceed/build-sm120/run/` (`b3.sh`, `b3client.py`, `b3-*.json`).

| Engine / mode | code | code | json | json | prose | prose | code 16K | edit | edit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| llama.cpp, live (no spec) | 71.1 | 70.8 | 70.9 | 71.1 | 71.2 | 71.2 | 69.9 | 70.7 | 70.5 |
| llama.cpp, MTP n-max 4 + ngram-mod | 103.8 | 117.0 | 116.3 | 122.0 | 67.6 | 51.1 | 97.8 | 175.5 | 181.1 |
| vx default, MTP `@embedded` | 225.1 | 260.1 | 243.8 | 266.0 | 175.2 | 156.7 | 203.8 | 248.5 | 255.5 |
| vx default, RadixArk DFlash2 | 146.9 | 226.0 | 219.0 | 264.6 | 169.6 | 159.4 | 201.5 | 248.0 | 232.1 |
| vx reproducible, no spec | 50.4 | 50.3 | 49.6 | 49.5 | 49.5 | 49.8 | 33.7 | 39.6 | 39.5 |
| vx reproducible, MTP `--draft 7` | 49.7 | 62.9 | 58.9 | 67.6 | 27.9 | 21.8 | 41.6 | 65.2 | 60.4 |

- **MTP in default mode** is 2.2-3.7x the live llama.cpp setup, prose included, and 1.4-3.1x the best Track A setup. Tokens per window: 4.6-7.4 on code and JSON, 1.7-2.3 on prose, about 8 on edits.
- **DFlash2** loads directly from the RadixArk safetensors (`VX_DFLASH2_MODEL`), but is not faster than MTP except for a tie or near-tie on some prompts. It also needs `VX_S3=reserve_extra_mb=2300`: with the automatic 1800 MB the drafter ran out of VRAM on the first request and every answer was empty.
- **The lossless claim holds in reproducible mode:** MTP output equals no-speculation output on 9/9 prompts, and two no-speculation runs also match 9/9. Speculation there is off unless `--draft N` is given. It is slow because all expert misses are pulled over PCIe (about 220 per one-row window, 760-1150 per eight-row window).
- **Default mode is not deterministic.** Repeats of the same prompt often differ, so `--no-relax` does not give parity there (2/9 prompts equal to `--draft 0`). It needs the quality gate.
- **PCIe link trap:** an idle card sits at Gen1/Gen2 and the probe then caches 3.7-7.3 GB/s instead of 57.9, which changes the placement plan. `b3.sh` repeats `vx probe --remeasure` until the link reads above 45 GB/s, and aborts otherwise. This corrects the B2 note: the B2 reproducible run had a slow probe, but at full link speed it only rises from 48 to 50 tok/s, so the probe was not the cause of its low speed.

### Quality screen: VoltaXceed default + MTP (2026-12-22)

The 20 auto-graded tasks (12 extraction, 8 planner exact-answer), greedy, thinking off, 4096 tokens max. llama.cpp is the live Qwen4 entry without speculation, one pass. VoltaXceed ran three passes because default mode varies between runs. Raw results: `q-*.json` in the run folder.

| Engine | Extraction mean F1 | Planner exact | Wall time for 20 tasks |
| --- | --- | --- | --- |
| llama.cpp, live | 0.981 | 5/8 | 260 s |
| vx default + MTP, pass 1 / 2 / 3 | 0.967 / 0.961 / 0.975 | 5/8, 6/8, 5/8 | 67 / 57 / 91 s |

- Planner scores match. Extraction is slightly lower in all three passes (mean 0.968, -0.013), mostly from `ex-08` (0.968 to 0.774-0.903), where it chose "maintains" instead of "develops" for some relations.
- In pass 3, two planner tasks (`pl-x3`, `pl-x6`) kept working until the 4096-token limit and gave no final answer. llama.cpp finished all 20.
- This is a screen, not the full gate of plan 4.0: 20 short tasks, no thinking, no coder tasks, one llama.cpp pass. It shows no large quality loss, and it cannot rule out a small one.

### Quality gate: VoltaXceed vs llama.cpp with and without MTP (2026-12-22)

Same Pi harness, prompts, thinking level and sampling (temperature 1.0) for all three. 34 results each: 8 planner exact-answer tasks x 2, 18 coder tasks x 1. "No MTP" reuses the phase 1 runs (64K context); the other two ran at 128K. Runs: `20261222-2009-vx-gate-planner`, `20261222-2015-vx-gate-coder`, `20261222-2148-lcmtp-gate-planner`, `20261222-2207-lcmtp-gate-coder`.

| | llama.cpp, no MTP | llama.cpp, MTP n-max 4 + ngram-mod | vx default + MTP, `--no-relax` |
| --- | --- | --- | --- |
| Planner exact | 15/16 | 16/16 | 16/16 |
| Coder tests | 14/18 | 13/18 | 14/18 |
| Total | 29/34 | 29/34 | 30/34 |
| Planner time, tokens | 1031 s, 74K | 1107 s, 85K | 312 s, 62K |
| Coder time, tokens | 5944 s, 419K | 6894 s, 477K | 5466 s, 637K |

- **Quality:** no difference this test can detect. With one run per coder task, a gap of one or two tasks is noise. A small loss in either MTP setup is not ruled out.
- **llama.cpp MTP does not help thinking-heavy work:** 74 tok/s decode on average, against about 73 without it. The A1/A3 gains came from short code and JSON with thinking off.
- **vx speed:** 3.3x faster than no MTP on planner time. Coder time is only 1.1x better, because vx wrote 1.5x the tokens and waited on tests the model wrote itself (`co-c06`: 22 minutes, `co-k02`: 12 minutes). Whether the longer answers are chance or an effect of its lossy expert skipping is open.
- **vx memory:** with sampling on, the automatic settings ran out of VRAM on the first request, and every later request failed too. The gate ran with `VX_S3="reserve_extra_mb=1200;grow=512"` and had no server errors.
- **Regraded:** `co-k02` for vx was first marked failed because the banned-word check matched `syscall` in a `/* */` comment. The check now strips all comments (same fix for `co-c04`). After it, all three answers pass; the table uses the corrected result, and `raw.jsonl` keeps the original.

### VoltaXceed with expert skipping off (2026-12-23)

`VX_S3="reserve_extra_mb=1200;grow=512;tail_skip=-1;tail_depth=-1"`, otherwise default mode + MTP with `--no-relax`. Decode tok/s, first pass per prompt, greedy.

| Expert skipping | code | code | json | json | prose | prose | code 16K | edit | edit |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| on (default) | 231.5 | 262.3 | 242.0 | 275.3 | 176.6 | 186.4 | 208.3 | 262.0 | 262.2 |
| off | 197.9 | 233.1 | 209.0 | 233.2 | 163.7 | 170.3 | 161.7 | 213.9 | 214.2 |
| change | -15% | -11% | -14% | -15% | -7% | -9% | -22% | -18% | -18% |

- **Still 2.3-3.3x the live llama.cpp entry.**
- **Closer to the strict mode:** with skipping off, 7/9 outputs equal `--mode reproducible` without speculation, which runs at 34-50 tok/s. Both passes also gave identical text on 9/9 prompts (4/9 with skipping on). Skipping was the main source of variation; the other lossy kernels still on (`hc3_expert`, `moe_cpu_act`, FP16 KV) rarely change a greedy token on these prompts.
- **Quality screen (20 tasks, one pass):** extraction F1 0.964, planner 5/8, 13.5K tokens. Within the range of the three passes with skipping on (0.961-0.975, 5-6/8). `ex-08` scores 0.774 here too, so skipping is not what costs those points.
- **The PLE table must be in RAM.** It is an 11.5 GB file (GGUF shard 2) read per token through the page cache. After the llama.cpp gate it was mostly evicted: decode fell to 50-113 tok/s and a 13.7K-token prompt took 78 s. Reading the file again was not enough, because shard 1 kept about 14 GB of page cache that is useless after loading. `b3.sh` and `gateserve.sh` now drop shard 1 from the cache, read shard 2, and abort if it is not resident. The VoltaXceed gate run above did not check this, so its times may be too high.

### B5: VoltaXceed settings for this card (2026-12-23)

Base: default mode + MTP, `--no-relax`, expert skipping off, `reserve_extra_mb=1200;grow=512`, 128K context. One change per run; harmonic mean of the first-pass decode tok/s over the 9 prompts.

| Setting | Mean tok/s | Expert misses per window | Verdict |
| --- | --- | --- | --- |
| base, first / last run | 196.7 / 199.7 | 105 / 104 | run-to-run spread about 1.5% |
| **`--ctx 65536`** | **222.1** | **62** | keep; same text as base on 9/9 prompts |
| `--prefill-ws-mb 1600` | 189.6 | 122 | slower |
| `ws_lend=1` | 199.3 | 105 | no slots were lent |
| `cpus=1-6` + `VX_CPU_ISA=avx512vnni` | 196.8 | 104 | not a valid test: the log still shows AVX2 and 2 workers |
| `--draft 4` | 194.7 | 79 | faster on prose and code 16K, slower on edits |
| 64K, `reserve_extra_mb=1200;grow=256` | 221.7 | 56 | no gain, less free VRAM |
| 64K, `reserve_extra_mb=600;grow=256` | 223.1 | 56 | within noise, less free VRAM |

- **Tuned setup:** `--ctx 65536` with `VX_S3="reserve_extra_mb=1200;grow=512;tail_skip=-1;tail_depth=-1"`. About 3.1x the live llama.cpp entry (which runs at 128K), and 3% below the 128K run with expert skipping on (mean 229).
- **Stress test:** two prompts of 53-55K tokens, one of 19K, temperature 1.0 and a dropped connection, on the same server after the speed run. All three 64K margin settings passed with no out-of-memory error. Lowest free VRAM: 228 MiB with `grow=512`, 128 MiB with `grow=256`. This is one short pass per setting, not a long soak, and other programs using the GPU reduce the margin.
- The CPU lane did no expert work in any run (`cpu items 0.0`).
- The PLE table cannot be locked in RAM yet: the locked-memory limit is 8 MB.

### coder-mini: llama.cpp vs VoltaXceed (2026-12-23)

12 short self-scoring coding tasks, direct chat harness, thinking effort medium, temperature 1.0, 128K context, one attempt per task and setup. Runs: `results/*-mini-{llama,vxorig,vxtuned}-128k`, and `results/*-cut32-*` for the reruns.

- **Setups:** llama.cpp with the live flags and no speculation; VoltaXceed "original" (expert skipping on); VoltaXceed "tuned" (skipping off). Both VoltaXceed setups use MTP and `reserve_extra_mb=1200;grow=512`.
- **Limits:** first run 16,384 answer tokens including thinking, and 5 minutes per task. Tasks that hit the token limit were rerun with 32,768 tokens and 15 minutes. The suite now uses 32,768.

| | llama.cpp | VoltaXceed original | VoltaXceed tuned |
| --- | --- | --- | --- |
| Passed, first run (16,384-token limit) | 8/12 | 4/12 | 5/12 |
| Cut off at the limit | 4 | 7 | 5 |
| **Passed, cut-off tasks rerun with a 32,768-token limit** | **9/12** | **7/12** | **6/12** |
| First run: time, tokens | 1973 s, 137,844 | 828 s, 151,322 | 885 s, 151,938 |
| First run: tokens per second of total time | 70 | 183 | 172 |

In 15 of the 16 cut-off answers the model was still thinking and had not started its answer. Each rerun is a fresh attempt, which slightly favours the setups with more cut-offs. With one attempt per task at temperature 1.0, a gap of one or two tasks can be chance. Both VoltaXceed setups finished `cm-04` and `cm-09` and got them wrong, while llama.cpp passed both. This was not repeated, so it is a hint of lower accuracy and not proof. The planned 64K round was cancelled.

**Decision:** VoltaXceed work is halted. Basalt already has Blackwell kernels, and its users report higher speeds on the same card. Next: llama.cpp, Basalt and Strata on our `UD-Q4_K_XL` file, then Basalt with its own NVFP4 model, using [Local-LLM-Benchmark](https://github.com/Maximo101/Local-LLM-Benchmark).

### B0: VoltaXceed host-only build (2026-12-22)

Built from commit 368e8b3 with `-DVX_CUDA=OFF`, GCC 16, inside bwrap (no network, source read-only, only `build-host/` writable). `ctest`: 11/11 passed. `vx plan` on our UD-Q4_K_XL for one 16 GB card, 48 GB RAM and 128K context accepts the model:
- one-time VRAM 5.36 GB (dense 2.44, KV 2.85);
- routed experts 21.4 GB, of which 10.1 GB (47 %) in VRAM;
- predicted expert hit rate 0.939 from routing-trace replay (their profile, not measured here);
- PLE 11.5 GB in RAM.

## Changelog

- 2026-12-23: Removed three models that overlapped with others: Inkling-2-Mini UD, Swift-Qwen4 and Ternary Bonsai. Their roles moved to Inkling GSQ (reviewer, ui), Qwen4 (ui-2) and Gemma 4 12B (docs). Inkling GSQ still needs a ui test.
- 2026-12-23: `coder-mini` finished at 128K: llama.cpp 9/12, VoltaXceed original 7/12, tuned 6/12. Cancelled the 64K round, raised the suite's answer limit to 32,768 tokens, and halted VoltaXceed.
- 2026-12-23: Started `coder-mini` on llama.cpp, original and tuned VoltaXceed. Added `docs/voltaxceed-benchmark.md`, a summary of all VoltaXceed results, also kept in the VoltaXceed repo.
- 2026-12-23: B5 tuning: 64K context gives 11-13 % over 128K; other settings gave nothing. Memory stress test passed.
- 2026-12-23: VoltaXceed with expert skipping off: 7-22 % slower, 2.3-3.3x live, output matches its strict mode on 7/9 prompts. Found the PLE page-cache slowdown.
- 2026-12-23: Three-way quality gate (section 8): no-MTP 29/34, llama.cpp MTP 29/34, VoltaXceed 30/34. Added the `coder-mini` suite (12 short self-scoring tasks, not run yet). Fixed comment handling in the `co-k02` and `co-c04` checks.
- 2026-12-22: Qwen4 speed B1, B2, B3 (VoltaXceed default + MTP: 2.2-3.7x live, lossless parity confirmed in reproducible mode only) and a 20-task quality screen, section 8.
- 2026-12-22: Qwen4 speed A1 (MTP draft length sweep and the lossless finding), A2 (DFlash2 drafter: no gain over MTP), A3/A4 (ngram-mod: 2.4–2.7× on edits; VRAM tuning: no gain) and B0 (VoltaXceed host build, 11/11 tests, planner accepts our GGUF), section 8.
- 2026-12-22: Wired ternary-bonsai-2.5-27b live as `docs` (alias moved from gemma-4-12b; 128K, 14.1 GB, 85 tok/s, all effort levels checked). Removed the gpt-oss-20b entry. Deleted the models without roles (`bench.py prune`): qwen4-35b-a3b-gsq (58 GB incl. its BF16 n-gram file), gpt-oss-20b (12.1 GB), lfm2.5-24b-a2b (10.9 GB), gemma-4-e2b (5.0 GB), nanbeige4.3-3b (4.4 GB). 71 GB freed; 709 GB free. Six models remain, all live.
- 2026-12-22: Wired lineup B into llama-swap (backup: `~/.config/llama-swap/config.yaml.bak-20261222-lineupA`). New live entries: inkling-2-mini (`reviewer`, `review`, `ui`), inkling-2-mini-gsq (`coder`, `code`), swift-qwen4-35b-a3b (`ui-2`); gemma-4-12b gained `extraction`; gpt-oss-20b lost its aliases. Each entry loaded and answered: inkling 14.4 GB / 87 tok/s, gsq 12.6 GB / 130 tok/s, swift 14.4 GB / 70 tok/s, gemma 10.5 GB / 183 tok/s. MCP bridge roles, contexts and effort maps updated (Inkling effort none…max checked against the live template). models.yaml marks the three new entries `live: true`. Nothing deleted.
- 2026-12-22: Extraction run finished (4 models, 96 answers, auto-graded): gemma-4-12b 98.1, lfm2.5 89.5, nanbeige 86.9, gemma-4-e2b 73.4. gemma-4-12b stays. Phase 1 is complete.
- 2026-12-22: Found that Inkling's chat template takes `reasoning_effort` (none … max, default 0.9 = high). The bench manifest had no mapping, so all Inkling runs were at high, including ui (which asked for medium). The MCP bridge now maps the effort scale for Inkling.
- 2026-12-22: Fast run finished (4 models, 100 answers; nanbeige dropped) and was judged blind. gemma-4-12b 91.7 (15 tasks), ternary-bonsai 92.1 (10 text tasks), lfm2.5 77.5, gemma-4-e2b 67.5. gemma-4-12b stays the fast model by the 3-point rule (20× faster, vision). Extraction run started at 15:18.
- 2026-12-22: Added swift-qwen4-35b-a3b as ui-2 (inkling-2-mini stays ui). Fixed `bench.py pack`: UI screenshots are now copied to `judge/shots/<task>-<label>/`, so judge packs no longer show model ids in paths. Started the fast run.
- 2026-12-22: Judged the ui run blind: swift-qwen4 88.5, inkling-2-mini 84.1, qwen4 74.5, ornith 61.0, muse 54.8, gemma-4-26b 53.1. Pruned the ui losers (gemma-4-26b-a4b, muse-glimmer-30b, ornith-1.5-35b-a3b) and the reviewer loser gemma-4-26b-a4b-gpu (12.9 GB). gpt-oss-20b stays because it is live; ternary-bonsai stays for the fast category.
- 2026-12-22: You picked inkling-2-mini (UD) as the reviewer.
- 2026-12-22: You picked inkling-2-mini (UD) as the ui model, before the ui run was judged. Recorded in `state/winners.json`; removed the ui bench entries from llama-swap. Nothing deleted.
- 2026-12-19: Local panel reviewed the fast and extraction suites (gpt-oss-20b and qwen4-35b-a3b, effort high). Accepted from qwen4: reword four extraction passages so the gold facts are stated outright (ex-01 Vertex Labs makes VertexDB, and the ambiguous "integrates with" clause is gone; ex-04 Dubois sentence split; ex-09 Orbis builds Atlas; ex-10 Costa is Strata Cloud's director); rules now say "X-based" counts as headquartered_in, "registered in"/office/plant does not, and "Dublin, Ireland" counts as located_in; extraction grading folds accents (Gdańsk = Gdansk); fast rubric fixes (fa-01 timestamp tolerance, fa-03 prompt now asks about sandboxing, fa-04 weekday mismatch in the transcript fixed, fa-05/06/09 wording, fa-10 31-vs-36-minute mismatch accepted either way, more accepted answer forms for fa-11/12/13). Accepted from gpt-oss: ex-12 now says "Cobalt Labs disclosed" so the organisation is the reporter. Rejected: gpt-oss's "Ehlert works_at Lumora" (the gold has no such triple), and qwen4's points on ex-06, ex-08, ex-11, fa-07 (migrate-config is in the v2 file), fa-08 (clamping and staleness are in the header), fa-14 and fa-15 (unambiguous). Found while checking qwen4's last point: numeric FINAL answers like "3 servers" failed to parse (letters were stripped, leaving "3ee"); grade_exact now takes the first number. This can only make old numeric answers more lenient.
- 2026-12-19: Reviewer run finished at 08:50 (6 models, 180 answers) and was judged blind. inkling-2-mini (UD) 97.6, inkling-2-mini-gsq 95.6, gemma-4-26b-a4b-gpu 87.3, muse-glimmer-30b 86.1, ternary-bonsai 83.9, gpt-oss-20b 74.9. Waiting for your pick; nothing deleted. The ui run is next.
- 2026-12-19: You picked qwen4-35b-a3b as the analyst (no files deleted). Wrote the 15 reviewer tasks and had the panel review them; downloaded gemma-4-26b-a4b-gpu and muse-glimmer-30b (muse uses a q8_0 KV cache). Wrote the fast (15) and extraction (12) suites and started downloading gemma-4-e2b, nanbeige4.3-3b and lfm2.5-24b-a2b. From here the categories run back to back without waiting for picks; nothing is deleted until you decide.
- 2026-12-19: Analyst run finished (bonsai at 02:45) and was judged blind. qwen4-35b-a3b 84.7, swift-qwen4 72.6, ternary-bonsai 62.8. Waiting for your pick.
- 2026-12-18: Dropped qwen3.8-27b-q3 from analyst on your request (dense, 20.9 tok/s). Deleted its files (13 GB). The run keeps qwen4's answers and continues with swift and bonsai.
- 2026-12-18: Wrote the 12 analyst tasks, reviewed them with the local panel, and fixed four rubric items. Started the downloads of qwen3.8-27b-q3 and ternary-bonsai-2.5-27b; the analyst run starts automatically when they finish. Fixed the stale planner status in the categories table.
- 2026-12-18: You picked inkling-2-mini-gsq as the coder. Deleted flint-v1.1 (25.1 GB); the other coder models are still needed by analyst, reviewer or ui. Removed the coder bench entries from llama-swap.
- 2026-12-18: Coder run finished (all 6 models, 108 answers). Merged into `results/20261218-coder-all`, judged blind, report written. Ranking: inkling-2-mini-gsq 82.5, swift 80.3, qwen4 UD 77.5, flint 71.4, inkling-2-mini 68.1, ornith 54.2.
- 2026-12-18: Added qwen4-35b-a3b (UD) to coder; it was missing from the candidate list. It runs after the other models.
- 2026-12-18: The coder run stopped after inkling-2-mini because the Pi proxy shutdown timed out. Fixed in `piproxy.py` and resumed with the last 3 models.
- 2026-12-18: Set coder to 1 repeat and restarted the run; flint keeps its first 5 tasks.
- 2026-12-18: Ran the 256K speed test with MTP off and on for the three Qwen4 models. MTP gives no consistent gain on this card.
- 2026-12-18: You picked qwen4-35b-a3b (UD) as the planner. Started the coder downloads (flint-v1.1, inkling-2-mini-gsq). The coder run starts automatically after the 256K speed test.
- 2026-12-18: Finished the planner run (6 models, 240 answers) and judged all 12 plan tasks blind. Results and a recommendation are above; the winner is your call.
- 2026-12-17: Turned your two briefs (shell and blog) into the ui tasks. Built the screenshot renderer and UI grading, and tested them end to end through Pi.
- 2026-12-17: Wrote the 18 coder tasks and verified them (stub fails, reference passes, prompts within budget). Checked them end to end through Pi.
- 2026-12-17: Switched to Pi as the harness for every category (your decision). Proxy and probes tested. A 3-task smoke run on gpt-oss-20b passed 3/3: Pi ran cargo test itself (3 tool calls, 4 model calls). `FINAL:` parsing now accepts markdown wrappers.
- 2026-12-17: Built the sandbox (escape test 8/8 blocked) and the harness. The smoke test passed. Wrote the planner tasks and verified their keys. Started the planner downloads.
