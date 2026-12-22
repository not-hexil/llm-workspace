# Plan: phase 1 model benchmark — automated, sandboxed, one category at a time

## Context
Phase 1 of `docs/local-llm-phases.md` chooses a model for each role. The user wants it run end to end. For each category:
1. I download the challengers, load them, benchmark them and summarize the results.
2. The user picks the winner.
3. I remove the losers and move to the next category.

`docs/benchmark.md` is the shared record and gets updated after every step. Models, and any code they write, run sandboxed so they can't damage the PC.

Focus areas: **reasoning**, **OS/kernel and system design (Rust/C++)**, and **tasteful UI design**.

Already decided:
- LFM2.5 competes in docs and extraction only.
- Four new models are added: Swift-Qwen4, Ternary Bonsai 2.5 27B, Inkling GSQ-RCO and Nanbeige4.3-3B.
- `ui` is a new category.
- Order is focus first.

What exists now:
- The live stack: llama-swap with API key, 3 models, and the MCP bridge in `~/Projects/llm-workspace/mcp/server.py`.
- A harness design on paper in phases doc §1.2–1.6: `run.py`, `speed.py`, `report.py`, task YAML files, and a blind judge skill. It runs tests in Docker.
- `~/Projects/llm-workspace/benchmark.sh` is stale: wrong repos, the old lineup, and an empty ISTA tag. It gets replaced.
- Docker is installed, but its daemon is off and the user is not in the `docker` group. That group would be root-equivalent, so Docker is not used.
- Installed tools:
  - Sandboxing: `bwrap` and `systemd-run` (systemd 262).
  - Kernel tests: `qemu-system-x86_64`.
  - Toolchains: rustc/cargo 1.100, gcc 16, clang 23, gdb.
  - UI rendering: Firefox 162, headless.
  - Memory and race checks: ASan, UBSan and TSan, built into gcc and clang. Nothing extra to install.

## Categories and challengers (run in this order)
| # | Category | Incumbent | Challengers |
|---|---|---|---|
| 1 | planner (reasoning) | Qwen4-35B-A3B UD-Q4_K_XL | Qwen4 GSQ-RCO Q4_K_S, Swift-Qwen4-35B-A3B, Inkling-2-Mini, Gemma 4 26B A4B, Ornith 1.5 |
| 2 | coder (OS/kernel, Rust/C++) | none | Flint-v1.1, Inkling-2-Mini (UD vs GSQ-RCO IQ3_S), Ornith 1.5, Swift-Qwen4 |
| 3 | analyst (system design) | Qwen4 (alias) | Swift-Qwen4, Ternary Bonsai 2.5 27B |
| 4 | reviewer | GPT-OSS 20B | Gemma 4 26B A4B all on GPU, Muse-Glimmer-30B, Inkling-2-Mini (UD vs GSQ-RCO), Ternary Bonsai 2.5 |
| 5 | ui (new) | none | Qwen4, Swift-Qwen4, Gemma 4 26B A4B, Muse-Glimmer-30B, Inkling-2-Mini, Ornith 1.5 |
| 6 | fast / docs / vision | Gemma 4 12B | Gemma 4 E2B (all tasks); LFM2.5-24B-A2B, Nanbeige4.3-3B, Ternary Bonsai (docs tasks only) |
| 7 | extraction | Gemma 4 12B | LFM2.5-24B-A2B, Gemma 4 E2B, Nanbeige4.3-3B |

Embedder and reranker stay in phase 3, with their own retrieval eval. Winners of earlier categories join later ones only where listed above.

## Sandbox (built first, then tested before any model runs)
1. **Inference: llama-swap and llama-server.** Models only produce text; they never get a shell or tools. Add a systemd drop-in `~/.config/systemd/user/llama-swap.service.d/sandbox.conf` with:
   - `NoNewPrivileges`, `PrivateTmp`, `ProtectSystem=strict`.
   - `ProtectHome=read-only` plus `ReadWritePaths=` for the model cache only.
   - `ProtectKernelTunables/Modules/Logs`, `ProtectControlGroups`, `RestrictNamespaces`, `RestrictSUIDSGID`, `LockPersonality`.
   - `MemoryMax=42G` and `TasksMax`, so a runaway load can't freeze the desktop.
   - Localhost-only networking (`IPAddressDeny=any`, `IPAddressAllow=localhost`). Models load with `--offline`.
   - GPU device nodes stay allowed.
   - Check with `systemd-analyze --user security llama-swap`. If an option doesn't work under the user manager, wrap the llama-server command in `bwrap` instead.
2. **Running code that models write** (coder tests, UI rendering). This is the real risk. New `bench/sandbox.py` runs every build, test or render through:
   - `systemd-run --user --scope -p MemoryMax=6G -p CPUQuota=400% -p TasksMax=512`, plus a hard `timeout`.
   - `bwrap --unshare-all --die-with-parent --new-session --cap-drop ALL`: no network; `/usr` and `/etc` read-only; a tmpfs `/tmp` and a throwaway copy of the fixture as the only writable dir; `$HOME` not mounted.
   - Cargo runs offline, with a sandbox-local `CARGO_HOME`. Fixtures use no third-party crates or vendor them.
   - Kernel tasks build with `x86_64-unknown-none` (install the target if missing) and boot in QEMU inside the same bwrap: `-nographic -no-reboot -nic none`, serial output to stdout, and the `isa-debug-exit` device for pass/fail.
   - UI tasks render with `firefox --headless --screenshot` at 1440 and 390 px wide, with a fresh profile in tmpfs and no network.
3. **Escape test before any real run.** A canary "model output" tries to write to `$HOME`, open a network socket, fork-bomb and allocate 20 GB. Each attempt must fail without harming the host.

## Harness (`~/Projects/llm-workspace/bench/`)
Based on the phases doc §1.3 code (`run.py`, `speed.py`, `report.py`), which already compiles. The bearer key is already added there. Changes:
- **`bench.py <category> <step>`** runs everything for one category:
  - `pull`: download with `uvx --from huggingface_hub hf download`, after a disk check. GSQ builds use `-m` plus `--ple`.
  - `up`: write the category's models into `config.yaml` between `# >>> bench:<cat>` markers; `--watch-config` picks them up.
  - `fit`: load each model, send a ~60K-token prompt, sample `nvidia-smi` for peak VRAM, and adjust `--n-cpu-moe` or `-c` until peak ≤ 14.5 GB.
  - `speed`, `run`, `grade`, `pack`, `report`.
  - `prune --keep <id>`: delete losers from the cache, config and prefetch, unless a later category still needs them.
  - `promote <id>`: set aliases and `ROLES`, add `EFFORT_KWARGS` for new families, update `~/.claude/CLAUDE.md` and the setup doc.
- **`sandbox.py`**, as above. It replaces Docker in the coder-test path.
- **`run.py`:** adds VRAM peak per call and auto-grading hooks (exact answers, test results, JSON F1, defect hits). Each model runs with its own reasoning settings; effort is high for planner, analyst and reviewer.
- **Blind judging:** I judge each category's packs blind, using a project skill at `.claude/skills/bench-judge/SKILL.md` (from phases doc §1.4). Judging is not delegated to local models, because it decides the outcome.
- **Unattended runs:** long runs go in the background. I'm notified when they finish, then grade, judge and report.
- `benchmark.sh` is deleted, because `bench.py` replaces it.

## Task sets (`bench/tasks/<category>.yaml`; fixtures in `bench/fixtures/`)
Scores are auto-graded wherever possible. The rubric score comes second.
- **planner, 20 tasks:**
  - 8 reasoning problems with exact answers (scheduling, constraint and logic puzzles, numeric proofs), auto-checked.
  - 12 decomposition and planning tasks for OS, kernel and system projects. Examples: migrating a frame allocator, writing a Rust async runtime, a crash-consistent journaling plan. Scored on a rubric with a checklist of required steps and risks.
- **coder, 18 tasks, graded by tests in the sandbox:**
  - Rust: SPSC lock-free ring, bitmap frame allocator, x86_64 page-table walker, ELF64 parser, slab allocator, and a `no_std` serial and IDT stub booted in QEMU.
  - C++: epoch-based reclamation, intrusive list, a memory pool with ASan/UBSan clean runs, an MPMC queue tested under TSan, an mmap file reader.
  - C: a buddy allocator, a ticket spinlock.
  - Ranking: tests passed, then sanitizer-clean, then rubric.
- **analyst, 12 tasks:** system design in depth. Examples: microkernel IPC, a log-structured file system, NUMA-aware allocation, failure-mode analysis. Each task hides required constraints; a checklist gives a semi-objective score, and a rubric judges depth.
- **reviewer, 15 tasks:** Rust `unsafe` UB, C++ data races, kernel locking and ordering bugs, flawed designs. Each has planted defects. Score = defects found minus false positives.
- **ui, 10 tasks:** dev-tool landing page, dense dashboard, settings page, CLI docs page, empty and error states, and more. HTML and CSS only, no external resources. Screenshots are taken at two widths. Contrast and overflow are checked automatically, and I judge taste blind: hierarchy, spacing, typography, color restraint, alignment and responsiveness.
- **fast / docs / vision, 15 tasks:**
  - Large-file summaries checked against planted facts, and doc drafts.
  - 5 screenshot or diagram questions with known answers. Only models that take images get these.
- **extraction, 12 tasks:** entities and relations as JSON against gold labels. Scores: schema validity, precision, recall and F1.

## Per-category loop
1. `pull` (shared models are downloaded once), then `up`, then `fit`.
2. `speed`, then `run` with 2 repeats, then `grade`, then `pack`. Long runs go in the background, often overnight.
3. I judge the blind packs, then `report`. I send you a summary: a ranked table with quality, tests, speed, VRAM, failure rate and worst task, plus my recommendation.
4. You pick the winner. Then `prune --keep` and `promote`, an update to `benchmark.md`, and the next category.

**Decision rule** (phases doc §1.6):
- Drop any model with more than 10% truncated, empty or error answers.
- Apply the time budget per call.
- Take the best quality; within 3 points, take the faster model.
- Coder ranks by tests first. Reviewer can keep two winners if they catch different defects.

## `docs/benchmark.md` (one shared record, updated every step)
- The machine and llama.cpp build, the method, and the sandbox description.
- One section per category: candidates with repo, tag and size; fit settings and VRAM peak; prompt and generation tok/s; quality, tests and F1; failure rate; notes; your decision, with date and reason.
- A changelog line per run.

## Doc and config changes
- **Phases doc §1.1:** add the 4 new models and the `ui` category; replace Docker with bwrap and systemd-run in §1.2; point at `bench.py`.
- **Live config:** the challenger blocks in `config.yaml` are temporary. Winners become aliases, and the setup doc and `~/.claude/CLAUDE.md` are updated per category.
- **Before building:** the harness design gets the standard design-review panel (`ask_panel`, reviewer plus planner, effort high, `max_tokens` 32768), per CLAUDE.md. I report which points I accept or reject.

## Verification
- The sandbox escape test passes: all 4 attacks blocked, host untouched. `systemd-analyze --user security` shows the hardening is in effect.
- A dry run of a 2-task "smoke" category with the 3 live models. It checks the full pipeline and that `benchmark.md` gets written.
- `prune` is run on a dummy model first. It must never touch the live lineup or a model a later category needs.
- After each `promote`: `local_status` shows the new aliases, and one `ask_local` per promoted role answers.

## Cost and time
- **Disk:** about 305 GB of new downloads in total; 892 GB is free. Each category downloads only its own models.
- **GPU time:** roughly 8–16 hours for the planner category (6 models × 20 tasks × 2 repeats). Other categories take less.
- **Judging:** I read every answer, which uses a lot of Claude tokens.
