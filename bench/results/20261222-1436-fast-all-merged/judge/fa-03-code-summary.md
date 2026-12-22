# Task fa-03-code-summary

## Prompt

Summarise this Python program for a new contributor: what it does, its command-line commands, how a
benchmark run flows, how answers are scored, and how the work that models trigger (agent runs, test checks)
is sandboxed. Stick to what the code shows.

Files given to the model (read them under bench/): fixtures/fast/harness_snapshot.py

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Purpose: benchmarks local LLMs through a llama-swap server per category, with models/categories from a config and tasks from YAML
2. Lists the subcommands correctly (list, pull, up, down, speed, fit, run, pack, report, prune)
3. Run flow: per model and repeat, either the Pi agent harness in a sandbox or a direct chat call; records VRAM peak and writes raw.jsonl, then grading
4. Scoring: exact answers (FINAL line), test checks run in a sandbox, JSON extraction F1, blind rubric or planted-defect F1 from a judge; mixed tasks weight tests 70 % / rubric 30 %
5. Isolation: tasks and checks run through sandbox.run / fixture copies; prune deletes losers only if no later category or winner needs them
6. No invented features or commands

## Answers

### Answer A

## Summary: `fixtures/fast/harness_snapshot.py`

**What it does**  
This file is a benchmark driver (`bench.py`) for **llama-swap**. It manages per-category "bench entries" (entries that register a model copy with fixed context in llama-swap's config) and orchestrates end-to-end benchmark runs: downloading models, tuning VRAM via `--n-cpu-moe`, executing inference, grading outputs, packing results, and reporting. The live lineup's own entries are never modified.

**Command-line commands** (all subcommands of `bench.py`)

| Command | Purpose |
|---|---|
| `list [category]` | List models / categories |
| `pull <category\|model-id>` | Download uncached models (HF download or CPU-only llama-server proxy) |
| `up <category>` | Add bench entries for a category to llama-swap config |
| `fit <category>` | Tune `--n-cpu-moe` per model until peak VRAM is near the 14.5 GB target, record template caps |
| `speed <category>` | Run inference at three depths (1000, 16000, 70% of context) |
| `run <category> [--repeats N] [--models a,b] [--only t1,t2] [--tasks file]` | Execute the benchmark: loads tasks, runs each model with VramPeak sampling, grades, and writes results |
| `pack <run_dir>` | Blind-judge pack: writes judge blocks + key.json from raw results |
| `report <run_dir>` | Join auto-grades + judge scores into `report.md` |
| `down <category>` | Remove a category's bench entries |
| `prune <category> --keep a[,b] [--yes]` | Delete loser models that no later category needs |

**Benchmark run flow (`run`)**

1. **Load tasks** from `tasks/<cat>.yaml` (or the category's default task file).
2. For each model in the category:
   - Unload previous VRAM baseline.
   - Start a `VramPeak` background thread to sample GPU memory usage.
   - Stream inference via `chat()` with a deadline, using either the Pi proxy or direct streaming.
3. **Grade** each run's output:
   - Exact-match grading (`grade_exact`) against the task's spec.
   - Check-file grading (`grade_check`) — verifies produced files and fenced code blocks in a fresh fixture copy.
   - JSON extraction grading (`grade_extract`) — F1 score on structured answers.
   - UI grading (`grade_ui`) — renders the site in the sandbox and scores screenshots.
4. Write `raw.jsonl`, `meta.json`, and call `pack()` to produce judge blocks, a key file, and a blind-pack report.

**Answer scoring**

- `grade_exact`: checks if the final answer matches the spec (exact or list of acceptable values).
- `grade_check`: grades a fresh fixture copy; passes if the changed files and fenced code blocks are correct.
- `grade_extract`: computes F1 on JSON-structured answers from extracted entities/relations.
- `grade_ui`: scores UI screenshots for overflow/errors and external resource references.
- `task_score` combines these (0–100) per task; `report` aggregates per-model mean ± SD, worst task, exact score, test pass rate, VRAM peak, and n-cpu-moe.

**Sandboxed model-triggered work**

- **Pi harness**: when `--harness pi`, each model's task is executed inside a throwaway sandbox work directory via `sandbox.run()`. A Pi agent is created with `pi_agent_dir()` — a `models.json` describing the bench model (id, name, context window, maxTokens, reasoning flag) and a PiProxy that connects to llama-swap over TCP (`socat`). The agent runs with input `["text"]` or `["text","image"]`.
- **Task execution**: `pi_task()` launches the Pi proxy with the model, runs the task in the sandbox, and cleans up the temp work dir. Fixtures are copied via `sandbox.copy_fixture()`, and test outputs are written to the sandbox.
- **Direct harness**: without Pi, tasks run as plain streaming chat calls against the llama-swap server.

In short, this driver orchestrates a full benchmark lifecycle — from model download through VRAM-tuned inference and grading — while keeping all model-triggered work inside isolated sandboxes (Pi agents or direct streams) so that agent behavior and test results are reproducible and safe.

### Answer B

This Python program is a benchmark driver designed to evaluate LLMs (specifically models running via `llama-swap`) across different categories of tasks. It handles model downloading, configuration, inference execution, automated and human grading, and reporting.

### Core Functionality & CLI Commands
The script provides a suite of commands to manage the benchmarking lifecycle:
*   `list`: Lists available models, their cached status, and the categories they belong to.
*   `pull`: Downloads model weights (from Hugging Face or manual paths) to the local cache.
*   `up` / `down`: Dynamically adds or removes benchmark entries (specific model configurations) from the `llama-swap` configuration file.
*   `fit`: Automatically tunes model parameters (like `n-cpu-moe`) to fit within a target VRAM limit and records template capabilities.
*   `speed`: Benchmarks inference speed (tokens per second) across different context depths.
*   `run`: Executes the primary benchmark, running a set of tasks for specified models.
*   `pack`: Generates a "judge" directory where every task's prompt, model answers, and automated test outputs are gathered for human review.
*   `report`: Generates a markdown report summarizing scores, speeds, and VRAM usage.
*   `prune`: Deletes model files that are no longer needed for the current or future categories to save disk space.

### Benchmark Run Flow
When `run` is executed, the following flow occurs:
1.  **Setup**: It creates a timestamped results directory and loads the tasks for the specified category.
2.  **Model Preparation**: For each model, it unloads other models from VRAM to ensure a clean baseline.
3.  **Inference**: It iterates through the tasks and repeats (defined in the category config). It calls the model via the `llama-swap` API (or directly).
4.  **Data Collection**: It captures the model's response, execution timings, and VRAM usage.
5.  **Grading**: It immediately runs automated checks (exact matches, test execution, or UI rendering) and logs the results.
6.  **Logging**: All raw results are saved to a `.jsonl` file.
7.  **Packaging**: After all runs finish, `pack` organizes the data into a human-readable format for evaluation.

### Scoring Mechanism
The script supports multiple ways to score answers:
*   **Exact Match**: Checks if the final line of a response (e.g., `FINAL: <answer>`) matches a specific string or number (within a tolerance).
*   **Check (Sandbox)**: Runs a bash command (like `pytest` or a build script) against the files produced by the model. It returns a PASS/FAIL and the last 2000 lines of output.
*   **Extraction (F1)**: For JSON outputs, it calculates the F1 score based on entities and relations compared against a "gold" standard.
*   **UI Auto-Score**: For web tasks, it renders the site and scores it based on the percentage of screenshots that rendered without horizontal overflow or errors.
*   **Weighted Scoring**: The `task_score` function combines these (e.g., tests might count for 70% of a task's score while a rubric counts for 30%).

### Sandboxing
The program utilizes a `sandbox` module to isolate the model's actions:
*   **Fixture Isolation**: For tasks with a "fixture," the script copies the original folder to a temporary directory. This ensures the model's edits do not affect the original benchmark files.
*   **Execution**: It runs the model's requested commands (via `bash`) inside this temporary directory with specific limits on memory (e.g., `6G`) and timeouts (e.g., `300s`).
*   **Pi Agent**: When using the `pi` harness, it spins up a specialized environment where the "Pi" coding agent can interact with the filesystem and tools within the sandbox, communicating via a Unix socket.
*   **Cleanup**: The sandbox directory is deleted immediately after the grading check completes.

### Answer C

# `fixtures/fast/harness_snapshot.py` — summary for new contributors

## What it does

Phase 1 benchmark driver: runs one **category** of models (defined in `models.yaml`) at a time, through **llama-swap** (a model-swapping server at `http://127.0.0.1:8080`, overridable via `LLAMA_SWAP_URL`). Each category gets a fixed context length, so every model in it runs at the same `-c`. Each model is exposed as a temporary "bench" entry `b-<model-id>` (never touching the live lineup's entries), answers a set of tasks, and its answers are auto-graded, packed for blind human judging, and finally joined into a report.

Key inputs/state:
- `models.yaml` — models (HuggingFace or manual sources, flags, `moe_layers`, `family`, `vision`, `live`) and categories (`models`, `ctx`, `max_tokens`, `effort`, `repeats`, `pi_tools`, `text_only`, `extra`)
- `tasks/<cat>.yaml` — the task list per category
- `state/*.json` — `fit` (tuned VRAM settings), `speed`, `winners`, config backup
- `~/Projects/llm-workspace/models` — model cache (`models--<repo>` HF dirs, `manual/`)
- `VRAM_TARGET_MIB = 14848` (14.5 GB), `BENCH_TTL = 600` s

## Commands

| Command | What it does |
|---|---|
| `list [cat\|model]` | List models with cache status and categories |
| `pull <cat\|model>` | Download uncached models (HF via `hf download` or a throwaway CPU-only `llama-server`; externally downloaded models wait for the file to appear in `manual/`) |
| `up <cat>` | Write the category's bench entries into llama-swap's `config.yaml` (generated block between `# >>> bench:` / `# <<< bench:` markers) and wait for them to appear in `/v1/models` |
| `down <cat>` | Remove the category's bench entries and wait for them to disappear |
| `fit <cat>` | Per model: load it, push ~75%-of-ctx prompt, record peak VRAM and chat-template caps; for MoE models step `--n-cpu-moe` by 2 (up if over target or error, down if under target − 1100 MiB) until the peak is in range |
| `speed <cat>` | Prompt/decode token rates at context depths 1000, 16000, 70% of ctx |
| `run <cat> [--repeats 2] [--models a,b] [--only t1,t2] [--tasks file] [--deadline 1800] [--harness pi\|direct] [--name]` | Main benchmark (default harness: `pi`) |
| `pack <run_dir>` | Regenerate blind-judge packs (also written automatically at end of `run`) |
| `report <run_dir>` | Join auto-grades + judge scores → `report.md` |
| `prune <cat> --keep a,b [--yes]` | Delete losing models that no later category needs (and drop orphaned HF repos); records keepers in `winners` state |

## How a benchmark run flows (`cmd_run`)

1. Select models and tasks, create `results/<timestamp>-<name>/` with `raw.jsonl`, `calls/`, and a `meta.json` at the end.
2. **Per model** (one swap per model, `unload_all` before it):
   - For the `pi` harness, start a `PiProxy` that bridges the sandbox's Pi agent to this model's bench entry and records call logs per task.
   - **Per task** (skipped if the task needs images and the model is `text_only`/non-vision), **per repeat**:
     - `VramPeak` threads a background `nvidia-smi` sampler (100 ms) to capture peak GPU memory for the task.
     - Execute: `pi_task` (agent in sandbox) or `chat` (single streamed chat call with `build_prompt` — inlines given files, appends `FINAL:` answer suffix for exact tasks or file-return instructions for check tasks).
     - Auto-grade the answer (below), append the record to `raw.jsonl`.
3. After all models: write `meta.json` and call `pack(run_dir)` for blind judging.

## How answers are scored

- **exact** (`answer` tasks): regex-finds the last ``FINAL: <answer>`` line; numeric answers compared with tolerance, otherwise normalized exact match against an accepted list.
- **check** (code tasks): runs the task's test command in a **fresh fixture copy** with the model's files overlaid; `check_ok` + last 2000 chars of output.
- **extract** (`gold` tasks): parses the last fenced block as JSON, builds entity/relation keysets, computes precision/recall/F1 against gold.
- **ui** (site tasks): renders the model's site in the sandbox with `render.py`; `ui_auto` = share of expected screenshots that rendered without horizontal overflow or error, minus 0.5 if the site references external resources (regex over html/css/js).
- **judge** (human): tasks with a `rubric` (each item 0/1/2) or `defects` (each found-and-correctly-explained = 1, plus false positives). `pack()` writes `judge/<tid>.md` with the prompt, brief, rubric/defects, and answers under shuffled letters A/B/C… so the judge doesn't see model names; the mapping is stored in `key.json`.
- **`task_score`**: weighted sum per task — exact/f1/defects at weight 1.0; check at 0.7 (or 1.0) plus rubric at 0.3 for mixed tasks; ui_auto at 0.15 plus rubric at 0.85; `report` shows mean ± sd of task means per model, worst task, exact/test pass rates, bad answers (errors, length-finish, or empty), median wall time, median output tokens, gen tok/s, VRAM peak, and n-cpu-moe.

## How model-triggered work is sandboxed

Everything the models trigger goes through the imported `sandbox` module (not defined in this file), which this file uses as:

- **`sandbox.copy_fixture(fixture)`** — gives each task a fresh copy of its fixture directory, so the model never touches the original. All work dirs are deleted in `finally` blocks.
- **`sandbox.run([...], work, timeout, mem, kvm, gui, binds, env, stdin, keep)`** — runs commands inside the sandbox, returning `stdout`/`stderr`/`ok`/`timed_out`/`wall_s`/`rc`.
  - **Pi agent runs** (`pi_task`): the whole Pi CLI launch (a `socat` TCP→Unix-socket bridge + `node pi-cli --mode json --no-session --provider bench`) runs in a sandbox with `mem=10G`, `tasks=1024`, `gui=True` for UI tasks, `PI_OFFLINE=1`, and binds: read-only `PI_RUNTIME` → `/opt/pi` and the proxy socket → `/run/llm.sock`. No secrets in the agent config — the proxy (`PiProxy`) adds the API key; the agent's `models.json` uses a dummy `apiKey: "sandbox"`.
  - **Test checks** (`grade_check`): `bash -c <check.cmd>` in a fresh fixture copy with `mem=6G`, task-specific timeout (default 300 s), optional `kvm`/`gui`.
  - **UI rendering** (`grade_ui`): `python3 /opt/render.py` with `gui=True`, `mem=6G`.

Guardrails visible in this file:
- Check grading only overlays the **task's own files** from the model's output — edits to tests or build files don't count; if the model produced no files, the last fenced code block is used instead.
- **Hidden tests** (`check.hidden`) are deleted from the agent's working copy and only exist in the grading copy.
- The Pi agent runs with `--no-session`, `maxRetries: 0`, and a per-task deadline enforced both by the sandbox timeout and the wall-clock deadline; timed-out runs are marked with an error rather than graded.
- After the agent finishes, only the task's checked files are read back as `produced` (for grading), and the whole work dir is removed.

`parse_pi_events` / `summarize_calls` additionally record tool-call counts, stop reason, Pi errors, and LLM-call stats (token counts, gen/prompt tok/s, finish reasons, length hits, denied calls) per task for the report.

### Answer D

This program is a benchmark driver designed to evaluate Large Language Models (LLMs) on specific task categories. It manages model downloading, configuration, inference execution, and automated grading.

### Core Functionality
The script coordinates the entire lifecycle of a benchmark:
1.  **Model Management**: Downloads and manages model weights (from Hugging Face or manual paths).
2.  **Configuration**: Dynamically updates a `llama-swap` configuration to include benchmark-specific model entries with fixed context windows and parameters.
3.  **Execution**: Runs inference tasks using either a "direct" chat call or a "Pi" agent harness.
4.  **Grading**: Automatically scores results based on exact matches, JSON extraction, unit tests, or UI rendering.
5.  **Reporting**: Aggregates results into a Markdown report with rankings and per-task metrics.

### Command-Line Interface
*   `list`: Shows available models, their download status, and categories.
*   `pull`: Downloads models for a category or a specific model ID.
*   `up` / `down`: Adds or removes benchmark entries from the `llama-swap` config.
*   `fit`: Tunes a model's CPU MoE layers to fit within a target VRAM limit.
*   `speed`: Benchmarks generation speeds across different prompt depths.
*   `run`: Executes the main benchmark for a category.
*   `pack`: Generates a "judge" directory with prompts and answers for manual review.
*   `report`: Generates a final `report.md` from a completed run.
*   `prune`: Deletes models from disk that are no longer needed for future categories.

### Benchmark Run Flow
1.  **Setup**: The script identifies the models and tasks for a category.
2.  **Iteration**: For each model and each task (repeated $N$ times):
    *   It unloads previous models from VRAM to ensure a clean baseline.
    *   It constructs a prompt (inlining files or providing a UI brief).
    *   It calls the model (via `chat` or `pi_task`).
3.  **Collection**: Results (answer, reasoning, tokens, VRAM peak) are saved to a `raw.jsonl` file.
4.  **Finalization**: The `pack` command creates a human-readable judging interface, and `report` generates the final statistics.

### Scoring Logic
The script uses several grading methods:
*   **Exact**: Checks if the model's `FINAL: <answer>` matches a specified string or numeric value (with tolerance).
*   **Extraction (F1)**: Parses a JSON block and calculates F1, Precision, and Recall against a "gold" set of entities/relations.
*   **Check (Unit Tests)**: Runs a shell command (e.g., `pytest`, `npm test`) against the files produced by the model.
*   **UI**: Renders a saved web site in a headless environment and checks for horizontal overflow or missing assets.
*   **Rubric/Defects**: Provides a framework for a human judge to score models based on specific criteria or "planted defects."

### Sandboxing and Execution
The program ensures safety and isolation through a `sandbox` module:
*   **File Isolation**: For "check" tasks, it copies a "fixture" directory to a temporary work directory.
*   **Process Isolation**: It runs model-generated code (or test suites) using `sandbox.run`, which executes commands via `bash` in the temporary directory.
*   **Resource Limits**: The sandbox enforces memory limits (e.g., `6G`) and timeouts (e.g., `300s`).
*   **Pi Harness**: When using the `pi` harness, the agent operates inside a container-like environment where the `pi` toolset is restricted to specific operations (`read`, `grep`, `find`, `ls`).

### Answer E

The file is provided inline in your message, so I'll summarize based on what the code shows.

---

## Summary of `harness_snapshot.py` — Phase 1 Benchmark Driver for llama-swap

### What it does
This is a benchmark driver that runs one model category at a time through the **llama-swap** model-serving pipeline. It handles the full lifecycle: downloading models (from HuggingFace or direct FDM), generating llama-swap bench entries (`b-<id>` config blocks with fixed context `-c`), running inference, grading answers, packing results, and producing a final report. Bench entries are copies of each model with the category's fixed context — every model in a category runs at the same `-c` — and the live lineup's own entries are never touched.

### Command-line commands
| Command | Purpose |
|---|---|
| `list [category]` | List bench entries (all models, or a single model) |
| `pull <category\|model-id>` | Download what isn't cached (HF download or CPU-only llama-server proxy) |
| `up <category>` | Add bench entries for the category to llama-swap config |
| `fit <category>` | Tune `--n-cpu-moe` to the VRAM target (~14.5 GB), record template caps |
| `speed <category>` | Run inference at different depths (1000, 16000, 70% of context) |
| `run <category> [--repeats N] [--models a,b] [--only t1,t2] [--tasks file]` | Execute the benchmark for a category |
| `pack <run_dir>` | Blind-judge pack: writes per-task judge reports with fenced code blocks |
| `report <run_dir>` | Join auto grades + judge scores → `report.md` |
| `down <category>` | Remove the category's bench entries from config |
| `prune <category> --keep a[,b] [--yes]` | Delete losers that no later category needs |

### Benchmark run flow (`run`)
1. **Load tasks** for the category from `tasks/{cat}.yaml`.
2. For each model (one swap per model):
   - Unload previous VRAM baseline.
   - If harness is `"pi"`: create a throwaway Pi agent in a sandbox work dir, launch a socat TCP proxy to the llama-swap server, and run the model via `pi_task`; otherwise use direct streaming chat calls (`chat`).
   - For each task (respecting `--only`, `--models`, `--repeats`):
     - Skip image tasks when `text_only` or no vision.
     - Stream a prompt with a hard wall-clock deadline, record VRAM peak via `VramPeak` (samples `nvidia-smi` every 100 ms).
     - Grade the answer: exact match (`grade_exact`), test checks (`grade_check`), extraction (`grade_extract`), UI (`grade_ui`).
   - Write `raw.jsonl`, `meta.json`, and call `pack(run_dir)`.
3. `pack` generates a judge report per task with fenced code blocks; `report` aggregates all grades into `report.md`.

### Answer scoring
- **Exact match** (`grade_exact`): matches the `FINAL:` line of the answer against the spec's number via regex; sets `exact_ok`.
- **Test checks** (`grade_check`): runs a fresh fixture copy in the sandbox, executes the check script via `sandbox.run`, and grades fenced code blocks (pass/fail).
- **Extraction** (`grade_extract`): for JSON extraction tasks, computes F1 over entities/relations.
- **UI auto-scoring** (`grade_ui`): renders the saved site in the sandbox with `/opt/render.py`, scores shots rendered without horizontal overflow minus external resource penalties.
- **Composite score** (`task_score`): exact match 70%, tests 30% (mixed), rubric 30%, UI auto 15%; returns 0–100 per answer. `report.md` includes a ranking table.

### Sandboxed model-triggered work
- **Agent runs** (`pi_task`): creates a throwaway work dir, writes a Pi agent config (`models.json` with a bench provider pointing to the model), and launches `PI_LAUNCH` (socat TCP listener → llama-swap server) via `sandbox.run`. The Pi agent executes the model prompt inside the sandbox.
- **Test checks** (`grade_check`): copies the fixture into a sandbox work dir, runs bash commands with memory limits (6G), and grades the output. `summarize_calls` parses Pi logs for completion tokens, gen_tok_s, finish, and denied calls.
- **UI rendering**: `save_site` copies model output to a site folder; `grade_ui` renders it in the sandbox with `/opt/render.py` and scores auto checks.
- **Direct mode** (harness=`direct`): skips the Pi agent and streams chat calls directly against the llama-swap server via httpx.

In short, the driver orchestrates a full benchmark pipeline where model execution is isolated either by a Pi sandbox agent or direct streaming, grading is multi-faceted (exact, test, extraction, UI), and results are packed into blind judge reports with a final ranked report.

### Answer F

This Python program is a benchmark driver for evaluating Language Models (LLMs) using a system called "llama-swap," which manages model configurations, benchmarking, and execution.

### Program Summary

The script orchestrates a complete workflow for running, testing, and reporting on LLM performance across different categories and models. It manages model downloads, configuration updates, inference calls (either via a direct API or a sandboxed Pi agent), and detailed result packaging.

Key components include:
1.  **Model Management:** It loads model definitions and categories from `models.yaml`. It handles caching and downloading models from Hugging Face or local manual directories.
2.  **Llama-Swap Configuration:** It dynamically generates configuration blocks for the llama-swap server (`config.yaml`) to register benchmark entries (`bench-<id>`) for each model within a category.
3.  **Benchmarking:** It provides commands to `fit` models to specific VRAM targets and `speed` models to measure token generation rates across various prompt lengths.
4.  **Inference:** It supports two modes for running tasks:
    *   **`direct`:** A streamed chat call to the llama-swap API.
    *   **`pi`:** A complex flow utilizing a sandboxed Pi agent environment (`pi_task`) to execute tasks, which involves running a custom script (`render.py`) and using the `read`, `grep`, `find`, `ls` tools within the sandbox.
5.  **Task Execution & Grading:** It loads tasks from YAML files, builds prompts, executes the model, and then grades the output based on several criteria:
    *   **Exact Match (`grade_exact`):** Checks if the final answer matches an expected string or number within a tolerance.
    *   **File Check (`grade_check`):** Runs the model's code/script within a sandbox to execute commands, checking if the resulting output matches expected behavior.
    *   **Extraction (`grade_extract`):** Evaluates the quality of JSON output by comparing extracted entities and relations against a "gold" standard.
    *   **UI Grading (`grade_ui`):** Renders generated HTML/CSS/JS (if applicable) in a sandbox using a `render.py` script and scores based on visual metrics like layout overflow and external resource usage.

### Command-Line Interface (CLI) Commands

The main entry point is invoked via `main()` with subcommands:

| Command | Description | Example Usage |
| :--- | :--- | :--- |
| **`list`** | Lists all models, showing their caching status and associated categories. | `uv run bench.py list` |
| **`pull`** | Downloads models that are not cached. | `uv run bench.py pull my-model-id` |
| **`up`** | Adds benchmark entries for a category to the llama-swap configuration and waits for models to become available. | `uv run bench.py up category_name` |
| **`down`** | Removes benchmark entries for a category from llama-swap. | `uv run bench.py down category_name` |
| **`fit`** | Tunes a model (adjusts `--n-cpu-moe` for MoE models) to a target VRAM peak while recording performance caps. | `uv run bench.py fit category_name --only model_id` |
| **`speed`** | Measures token generation speed across several prompt depths for a category. | `uv run bench.py speed category_name --only model_id` |
| **`run`** | Executes a benchmark run for a category, model(s), and specific tasks. | `uv run bench.py run category_name --models m1,m2 --tasks task1.yaml --name my_run` |
| **`pack`** | Takes a results directory and packages the raw logs, judge files, and final reports (`report.md`). | `uv run bench.py pack results_dir` |
| **`report`** | Generates a final report (`report.md`) from a run directory, combining auto-grades and judge scores. | `uv run bench.py report results_dir` |
| **`prune`** | Deletes unused or underperforming models from a category, optionally keeping some for later categories. | `uv run bench.py prune category_name --keep m1,m2 --yes` |

### Benchmark Run Flow (`cmd_run`)

The `cmd_run` command defines the main flow:

1.  **Setup:** Loads tasks for the specified category and model(s). Sets up a unique run directory.
2.  **Per Model Loop:** Iterates through each model specified.
    *   **VRAM Reset:** Unloads all previous model configurations to establish a clean VRAM baseline.
    *   **Task Loop:** Iterates through each task associated with the model.
        *   **Inference Setup:** Determines if the execution will be **`pi`** (using the Pi agent) or **`direct`** (using `chat` to the API).
        *   **Execution:**
            *   If **`pi`**: A Pi Proxy is initialized, the Pi agent environment is set up, and `pi_task` is called.
            *   If **`direct`**: A standard `chat` call is made to the llama-swap server.
        *   **Result Collection:** The response (`res`) includes the answer, any generated files (`produced`), and performance metrics (VRAM peak, token counts, timings).
        *   **Grading:** The collected answer is passed through grading functions:
            *   If the task has an **`answer`**: It's scored using `grade_exact`.
            *   If the task has a **`check`**: The model's output is executed in a **sandbox** using `grade_check` to validate its code/script.
            *   If the task has a **`gold`**: The output is checked against a JSON structure using `grade_extract`.
            *   If the task has a **`ui`**: A website is generated, rendered in a **sandbox** using `grade_ui`, and visual metrics are scored.
        *   **Logging:** The final result (including scores and metrics) is written to a `.jsonl` file in the run directory.
3.  **Packaging:** After all models/tasks are run, `pack` is called to compile all raw logs, judge results, and create the final `report.md`.

### Sandboxing Mechanism

The system uses two primary sandboxing methods based on the command:

1.  **Pi Agent Sandbox (for `harness="pi"`):**
    *   The agent runs inside a dedicated, throwaway work directory.
    *   It has a `.home/.pi/agent` directory where model configurations are stored.
    *   It uses a specific launch command (`PI_LAUNCH`) that sets up a TCP socket connection to the llama-swap server and runs the `pi-coding-agent` CLI.
    *   The agent is granted access to the environment via a proxy setup, allowing it to use predefined tools (`read`, `bash`, `edit`, `write`, etc.).

2.  **Fixture Sandbox (for `check` and `ui` tasks):**
    *   For tasks requiring code execution (`check`) or UI rendering (`ui`), a copy of the task's fixture directory is made into a temporary work directory.
    *   **Code Execution (`grade_check`):** The model's output is written to files in this sandbox. A shell command specified in the task (`chk["cmd"]`) is executed via `sandbox.run` within this isolated environment, checking the exit code and output.
    *   **UI Rendering (`grade_ui`):** A `render.py` script is executed in the sandbox, taking the generated site files and shot definitions to produce screenshots and metrics.
    *   **Cleanup:** After execution, the entire sandbox directory is recursively deleted (`shutil.rmtree`).

### Answer G

Here's a summary of `fixtures/fast/harness_snapshot.py` based on what the code actually shows.

## What it does

This is the **Phase 1 benchmark driver**. It runs a *category* of LLM models (from `models.yaml`) one category at a time, serving them through **llama-swap** (a local LLM proxy on `http://127.0.0.1:8080`), and it **sandboxes the code-check work** each model produces. For each category it:

- Downloads/caches the model weights (`pull`),
- Registers per-model "bench" entries in the llama-swap config (so every model in a category runs at the same fixed context `-c`),
- Tunes `--n-cpu-moe` to a VRAM target (`fit`),
- Runs the category's tasks (`run`), auto-grades the answers,
- Packs the results into **blind judge files** (`pack`), and
- Joins auto-grades + human-judge scores into a report (`report`).

Key paths/ constants:
- `ROOT` = this file's directory; `WS` = `~/Projects/llm-workspace`; `CACHE` = `WS/models`; `MANUAL` = `CACHE/manual`
- `SERVER` = the local `llama-server` binary; `CONFIG` = `~/.config/llama-swap/config.yaml`
- `STATE` = `ROOT/state` (JSON state: `fit`, `speed`, `winners`, plus a `config.yaml.bak`)
- `VRAM_TARGET_MIB = 14848` (14.5 GB), `BENCH_TTL = 600`

The model metadata lives in `models.yaml` (`MANIFEST` → `MODELS`, `CATS`, `EFFORT`). Bench entries are **copies** of each model with the category's fixed context, and the live lineup's entries are never touched.

## Command-line commands

`uv run bench.py <cmd>` (from `main()`):

| Command | What it does |
|---|---|
| `list [category]` | List models, whether cached, and which categories they belong to |
| `pull <category\|model-id>` | Download what isn't cached (HF via a throwaway CPU `llama-server`; external/FDM waits for a manual download) |
| `up <category>` | Add the category's bench entries (`b-<id>`) to the llama-swap config and wait until they're live |
| `fit <category>` | Per model: load, push a ~75% of ctx prompt, record peak VRAM + template caps; for MoE, step `--n-cpu-moe` by 2 until peak sits at the target |
| `speed <category>` | Measure prompt/gen tokens/s at several context depths (incl. MTP draft metrics) |
| `run <category> [--repeats 2] [--models a,b] [--only t1,t2] [--tasks file] [--name] [--deadline] [--harness pi\|direct]` | Run the benchmark (default harness: `pi`) |
| `pack <run_dir>` | Write the blind judge packs (also done automatically by `run`) |
| `report <run_dir>` | Join auto grades + judge scores → `report.md` |
| `down <category>` | Remove the category's bench entries |
| `prune <category> --keep a[,b] [--yes]` | Delete losing models no later category needs |

## How a benchmark run flows (`cmd_run`)

1. Resolve the category's models (or `--models`), load tasks from `tasks/{cat}.yaml` (or `--tasks`), filter by `--only`, set repeats.
2. Create a run dir under `results/` and open `raw.jsonl` (append).
3. **For each model** (one swap per model):
   - `unload_all()` to get a clean VRAM baseline, sleep.
   - If `--harness pi`: create the call-log dir and enter `PiProxy(PI_SOCK, BASE_URL, api_key(), bench_id(mid), ..., calls_dir/mid/_.jsonl)`.
   - **For each task**: skip image tasks for text-only or non-vision models.
   - **For each repeat**:
     - Wrap the call in `VramPeak()` (samples GPU `memory.used` every 100 ms in a background thread).
     - If Pi: set `proxy.kwargs`/`proxy.max_tokens` and call `pi_task(...)`. Otherwise (direct): one streamed `chat()` call with `build_prompt(task)` and any images.
     - Add `vram_peak_mib`.
     - Grade by task type: `grade_exact` (has `answer`), `grade_check` (has `check`), `grade_extract` (has `gold`), `grade_ui` (has `ui`; for direct harness, first `site_from_answer` to extract fenced blocks).
     - Write one JSONL record (model, task_id, repeat, all fields) and flush.
   - Exit the proxy when done.
4. Write `meta.json`, then call `pack(run_dir)` (builds the judge packs).

### Two harnesses
- **`pi` (default):** runs the model as a Pi coding agent inside the sandbox (`pi_task`), which can call tools, edit files, and run builds.
- **`direct`:** a single streamed chat completion — the prompt inlines the relevant files and asks the model to return a fenced code block or a `FINAL:` answer.

### `pack` (blind judging)
For each task that has a `rubric` or `defects` (i.e. `judged`), it shuffles the records, labels them A, B, C…, and writes a per-task markdown file containing the prompt, brief, given files, the rubric/defects list, and each answer (with auto test PASS/FAIL + output, UI screenshots + overflow/external-ref checks, and the files the model left behind). It also writes `key.json` mapping `(task, label) → (model, repeat)`, so a human can judge **without knowing which answer came from which model**.

## How answers are scored

Auto-grading is per task type (all in `cmd_run`, using the `grade_*` functions):

- **Exact (`answer`):** parse the last `FINAL: <answer>` line. Compare as a number (with `tol`) or as a normalized string (case/punctuation/whitespace-insensitive) against the expected value(s).
- **Check (`check`):** run the task's build/test command in a fresh sandboxed copy (`grade_check`) → `check_ok` (bool) + `check_output`.
- **Extract (`gold`):** parse the last fenced block as JSON and compute **F1 / precision / recall** over the entity+relation keyset vs the gold data (`grade_extract`).
- **UI (`ui`):** render the saved site in the sandbox (`grade_ui`). Auto-score = fraction of screenshots rendered **without horizontal overflow**, minus a **0.5 penalty if external resource references** are detected.

Then `task_score` combines the parts into a **0–100 weighted score** per answer:
- `exact_ok` → weight 1.0, `f1` → weight 1.0,
- rubric (with judge) → weight `0.3` if there's a check, `0.85` if there's a UI auto, else 1.0; score = `100 * sum(judge items) / (2 * len(rubric))` (each rubric item is 0–2),
- defects (with judge) → weight 1.0; score = 100 × F1 where `found = sum(judge items)`, `fp = false_positives`, `rec = found/len(defects)`, `prec = found/(found+fp)`,
- `check_ok` → weight `0.7` if there's a rubric else 1.0,
- `ui_auto` → weight 0.15.

The result is the weighted mean. `cmd_report` then aggregates per model (mean ± sd of task means, worst task, exact/test pass counts, bad answers, median wall time / output tokens / gen speed / VRAM peak / n-cpu-moe), writes a ranking, and a per-task mean table.

## How the model-triggered work is sandboxed

Isolation is delegated to an imported `sandbox` module (`from sandbox import ...` / `import sandbox`) — the implementation itself isn't in this file, but the interface this file uses shows the sandboxing pattern clearly:

1. **Fresh fixture copy per task.** `sandbox.copy_fixture(fixture)` makes a throwaway copy of the fixture. All model work happens in that copy; the original fixture is never modified. The work dir is deleted in a `finally` block (`shutil.rmtree`).

2. **Agent (Pi) run via `sandbox.run`.** In `pi_task`, the Pi CLI is launched inside the sandbox:
   ```python
   sandbox.run(["bash", "-c", PI_LAUNCH, "_", "--model", bench_id(mid),
                "--tools", tools, *args, PI_MESSAGE],
               work, timeout=int(deadline_s), mem="10G", tasks=1024,
               gui="ui" in task,
               binds=[("ro", PI_RUNTIME, "/opt/pi"), ("rw", PI_SOCK, "/run/llm.sock")],
               env={"PI_OFFLINE": "1", "NO_COLOR": "1"},
               stdin=prompt.encode(), keep=64 * 1024 * 1024)
   ```
   - Runs with a **wall-clock timeout**, a **10 GB memory cap**, a **1024 task limit**, and optional GUI.
   - **`binds`** mount the Pi runtime **read-only** at `/opt/pi` and the LLM socket **read-write** at `/run/llm.sock`.
   - The Pi agent config (`pi_agent_dir`) is written into the work dir with **no secrets** — the model config uses `apiKey: "sandbox"`, and the `PiProxy` injects the real API key and logs calls to the `.jsonl` file.
   - `PI_LAUNCH` starts `socat` to forward `127.0.0.1:8080` → `/run/llm.sock`, then runs `node {PI_CLI} --mode json --no-session --provider bench`.

3. **Test checks via `sandbox.run` on the fresh copy.** `grade_check` overlays only the task's own files (from the agent's `produced`, which `pi_task` collects only for `check_files(chk)` — so edits to tests/build files are **not** carried over), then runs `chk["cmd"]` with `timeout`/`mem`/`kvm`/`gui`. Only the task's own files are taken over, so the model can't game the tests.

4. **UI rendering via `sandbox.run`.** `grade_ui` renders the saved site with `python3 /opt/render.py ...` inside the sandbox, binding `render.py` read-only at `/opt/render.py`.

The sandboxed command returns an object with `.stdout`, `.stderr`, `.rc`, `.timed_out`, and `.wall_s`, which the grading

### Answer H

This Python program is a benchmark driver for evaluating language models, likely within a framework called "llama-swap." It orchestrates downloading models, running inference/tasks, and generating reports.

Here is a summary for a new contributor:

### What it does
The script manages the lifecycle of language model evaluations based on predefined **categories** and **models**. It handles:
1.  **Model Management**: Downloading model weights (from Hugging Face or local manual directories), configuring llama-swap, and managing cached files.
2.  **Benchmarking**: Running models on specific tasks, recording performance metrics (like VRAM usage and token generation speed), and capturing outputs.
3.  **Task Execution**: It supports running tasks that require code generation, file creation, and running external checks (sandboxed via a `sandbox` module).
4.  **Reporting**: It compiles results from runs into a comprehensive `report.md`.

### Command-Line Commands
The script is executed via `uv run bench.py` (as seen in the docstring) and supports the following main commands:

*   **`list [category]`**: Lists models in a category, showing their status (LIVE/cached) and associated categories.
*   **`pull <category|model-id>`**: Downloads models that are not cached.
*   **`up <category>`**: Adds bench entries for models in a category to the llama-swap configuration and waits for them to be available.
*   **`down <category>`**: Removes the bench entries for a category from the llama-swap configuration.
*   **`speed <category> [--only model_list]`**: Runs the model on a series of increasing prompt lengths to measure token generation speed.
*   **`fit <category> [--only model_list] [--no-tune]`**: Tunes models (specifically MoE layers) by running inference with a prompt subset to find an optimal configuration based on VRAM targets.
*   **`run <category> [--repeats N] [--models a,b] [--only model_list] [--tasks file] [--name name] [--deadline seconds] [--harness pi|direct]`**: The main benchmarking command. It executes tasks for specified models/tasks, optionally using either a **`pi`** agent harness or a **`direct`** streamed chat call.
*   **`pack <run_dir>`**: Takes a completed run directory, judges the results, and generates a detailed `report.md`.
*   **`report <run_dir>`**: Generates a report from a completed run directory.
*   **`prune <category> --keep a,b [--yes]`**: Deletes models in a category that are not kept, based on whether they are in a specified `keep` list or are needed for later categories.

### Benchmark Run Flow (`cmd_run`)
The `cmd_run` command dictates the flow:
1.  **Setup**: It loads tasks for the specified category, sets up a unique `run_dir`, and initializes a shared `httpx.Client`.
2.  **Model Iteration**: It iterates through the selected models. For each model, it first calls `unload_all()` to clean up VRAM.
3.  **Task Iteration**: For each task associated with the model, it runs the task for a specified number of `repeats`.
4.  **Inference**:
    *   If `--harness pi` is used, it initializes a `PiProxy` and calls `pi_task`, which launches the model inside a sandboxed environment using the `node <PI_CLI>` script.
    *   If `--harness direct` is used, it calls the standard `chat` function (a direct streamed API call).
5.  **Metric Collection**: During inference, it monitors GPU memory usage using `VramPeak`. The inference function captures answer, reasoning, token usage, and wall-clock time.
6.  **Grading**: After inference, the answer is scored based on the task type:
    *   **`grade_exact`**: Scores the final answer against an expected exact string or number.
    *   **`grade_check`**: If a task has a `check` section, it executes the task's command (`chk["cmd"]`) inside the sandbox with the model's output to verify correctness.
    *   **`grade_extract`**: If a task has a `gold` section, it uses JSON entity matching (entities and relations) to score the extracted data (e.g., JSON output).
    *   **`grade_ui`**: If a task has a `ui` section, it renders the model's output into a webpage using `render.py` and scores the rendering quality based on screenshot metrics.
7.  **Logging**: All results (answer, metrics, generated files) are logged to `raw.jsonl`.
8.  **Packing**: After all runs, `pack` is called to generate the final `report.md` by comparing the results against the ground truth/rubrics.

### Sandboxing Mechanism
The sandboxing is primarily managed by the `sandbox` module and the `pi_task` function:

*   **Fixture Copying**: Before running a task, the script creates a copy of the task's fixture directory (`ROOT / fix`) into a temporary work directory (`work`). This isolates the execution environment.
*   **Execution Environment**: The model is run within this `work` directory.
*   **`pi_task` (Pi Harness)**:
    *   It sets up a `.home/.pi/agent` directory to configure the model provider for the Pi runtime.
    *   It prepares the necessary tools (e.g., `read`, `bash`, `write`) for the agent to use.
    *   It executes the model via a shell command (`PI_LAUNCH`) using `socat` to pipe I/O to the local `llama-swap` socket (`/run/llm.sock`), ensuring the model's interaction is mediated and constrained by the Pi runtime environment.
*   **Test Checking (`grade_check`)**: When a task requires validation:
    *   The model's produced files (if any) are overlaid onto the fixture copy.
    *   The task's specific command (`chk["cmd"]`) is executed *inside* the `work` directory using `sandbox.run`. This ensures that any code execution or external commands performed by the model are contained and isolated.
*   **UI Rendering (`grade_ui`)**: For UI tasks, it sets up a separate temporary environment, copies assets, and runs the `render.py` script, again keeping the process isolated.
*   **Cleanup**: Crucially, after every run, the entire temporary `work` directory is deleted using `shutil.rmtree(work, ignore_errors=True)` to ensure no artifacts from one run bleed into the next.
