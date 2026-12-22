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

### Answer B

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
