# llm-workspace

A local LLM stack on one consumer GPU (RTX 5070 Ti 16 GB, Ryzen 7 9700X, 48 GB RAM). I use it to hand off the manual labour of software work to small local models.

## Why

Claude Code is my main tool, and its time is best spent on delicate work: security-sensitive changes, tricky debugging, final decisions. A lot of everyday work is neither delicate nor hard, just long:

- summarising big files and logs
- first drafts of code, docs and boilerplate
- extracting entities and relations to JSON
- second-opinion reviews of a plan or a diff
- HTML/CSS drafts
- small, well-scoped agentic tasks in one repository

The local models do that work, either as tools Claude Code calls (`ask_local`, `ask_panel`) or as agents in [Pi](https://pi.dev) on their own. That leaves my own energy for planning, design and review, and Claude Code for the parts where mistakes are expensive. Local output is treated as a draft and checked before it is used.

## Setup at a glance

- **llama.cpp + llama-swap** serve one model at a time on `127.0.0.1:8080`, swapping on demand: a few seconds for most models, about a minute for the 35B ones. The service runs sandboxed by systemd with an API key.
- **MCP bridge** (`mcp/server.py`): `ask_local`, `ask_panel`, `local_status` and `unload_local` for Claude Code. It maps roles to models, sets the effort level per model family and sends files by absolute path.
- **Pi coding agent** with local extensions:
  - **Web:** web search through a local SearXNG instance, plus page fetch.
  - **Workflow:** role switching (`/role`), GPU status (`/swap`), and subagents with scout, planner, reviewer and worker presets.
  - **Safety:** a guard for risky commands and secrets.
  - **Project scope:** bash runs in bubblewrap. The current project is writable, everything else is read-only, and other projects are hidden. Any change outside the project needs my approval with the changes listed. Network is internet only, with localhost and LAN blocked (pasta), or off.
- **Benchmark harness** (`bench/`): sandboxed, blind-judged suites per role. Model-written code runs with no network and a throwaway home directory.

Details:

| Doc | Covers |
| --- | --- |
| [docs/local-llm-setup.md](docs/local-llm-setup.md) | Install, llama-swap config, sandboxing, MCP bridge, Claude Code wiring |
| [docs/pi-setup.md](docs/pi-setup.md) | Pi, SearXNG, extensions, subagents, project scope and network sandbox |
| [docs/benchmark.md](docs/benchmark.md) | Phase 1 results per category, decisions, changelog |
| [docs/benchmark-methodology.md](docs/benchmark-methodology.md) | How the benchmark was built and run, model cards |
| [docs/local-llm-phases.md](docs/local-llm-phases.md) | Roadmap and phase status |

## Models (phase 1, selected 2026-12-22)

Each role was benchmarked against several candidates. Scores are blind-judged rubric percentages, or test-based where there were tests (full tables in [docs/benchmark.md](docs/benchmark.md)).

| Role | Model | Context | Speed | Phase 1 result |
| --- | --- | --- | --- | --- |
| planner / analyst | Qwen4 35B-A3B (UD-Q4_K_XL) | 128K | ~70 tok/s | planner 86.7, analyst 84.7 (best of 3) |
| coder | Inkling-2-Mini GSQ-RCO (IQ3_S) | 64K | ~100–120 tok/s | 82.5, 15/18 test suites passed (Rust, C++, C, a no_std kernel in QEMU) |
| reviewer | Inkling-2-Mini GSQ-RCO, same loaded model as coder | 64K | ~100–120 tok/s | 95.6, found 94 % of planted defects |
| ui | Inkling-2-Mini GSQ-RCO, same loaded model as coder | 64K | ~100–120 tok/s | not tested on ui yet |
| ui-2 | Qwen4 35B-A3B, same loaded model as planner | 128K | ~70 tok/s | 74.5 |
| fast / vision / extraction | Gemma 4 12B | 128K | ~90–180 tok/s | fast 91.7, extraction F1 98.1 |
| docs | Gemma 4 12B, same loaded model as fast | 128K | ~90–180 tok/s | 87.7 on documents |

Also tested and dropped: GPT-OSS 20B, Gemma 4 26B-A4B, Gemma 4 E2B, Qwen4 GSQ-RCO, Ornith 1.5, Flint v1.1, Muse-Glimmer 30B, LFM2.5-24B-A2B and Nanbeige4.3-3B (see the model cards in the methodology doc).

## Layout

```
bench/   benchmark harness, tasks, fixtures, results (screenshots and fonts not tracked)
docs/    setup, benchmark and methodology docs
ext/     plans for external projects (VoltaXceed)
mcp/     MCP bridge for Claude Code
models/  GGUF weights (not tracked)
src/     llama.cpp checkout (not tracked)
```

## Next

Find the fastest engine for Qwen4-35B-A3B on this GPU that does not lose answer quality. llama.cpp, [Basalt](https://github.com/jesdga95/basalt) and [Strata](https://github.com/Niko1221/Strata) are being tested on the same GGUF file. Work on the [VoltaXceed fork](https://github.com/not-hexil/VoltaXceed) is halted since 2026-12-23; its results are in [docs/voltaxceed-benchmark.md](docs/voltaxceed-benchmark.md) and the old plan in [ext/plan.md](ext/plan.md).
