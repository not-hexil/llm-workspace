"""Phase 1 benchmark driver: one category at a time, through llama-swap, code checks sandboxed.

  uv run bench.py list [category]
  uv run bench.py pull <category|model-id>        download what isn't cached
  uv run bench.py up <category>                    add bench entries (b-<id>) to llama-swap config
  uv run bench.py fit <category>                   tune --n-cpu-moe to the VRAM target, record template caps
  uv run bench.py speed <category>
  uv run bench.py run <category> [--repeats 2] [--models a,b] [--only t1,t2] [--tasks file]
  uv run bench.py pack <run_dir>                   blind judge packs (written by run as well)
  uv run bench.py report <run_dir>                 join auto grades + judge scores → report.md
  uv run bench.py down <category>                  remove the category's bench entries
  uv run bench.py prune <category> --keep a[,b] [--yes]   delete losers no later category needs

Bench entries are copies of each model with the category's fixed context, so every model in a
category runs at the same -c. The live lineup's own entries are never touched.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import unicodedata
import shutil
import statistics as st
import string
import tempfile
import subprocess
import sys
import threading
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path

import httpx
import yaml

import sandbox
from piproxy import PiProxy

ROOT = Path(__file__).resolve().parent
WS = ROOT.parent                                           # ~/Projects/llm-workspace
CACHE = WS / "models"
MANUAL = CACHE / "manual"
SERVER = WS / "src/llama.cpp/build/bin/llama-server"
CONFIG = Path.home() / ".config/llama-swap/config.yaml"
STATE = ROOT / "state"
BASE_URL = os.environ.get("LLAMA_SWAP_URL", "http://127.0.0.1:8080")
VRAM_TARGET_MIB = 14848                                    # 14.5 GB peak, desktop included
BENCH_TTL = 600


def api_key() -> str:
    key = os.environ.get("LLAMA_SWAP_API_KEY")
    if not key:
        env = Path.home() / ".config/llama-swap/env"
        m = re.search(r"^LLAMA_SWAP_API_KEY=(\S+)", env.read_text(), re.M)
        key = m.group(1) if m else ""
    return key


def client(read: float | None = None) -> httpx.Client:
    return httpx.Client(base_url=BASE_URL, headers={"Authorization": f"Bearer {api_key()}"},
                        timeout=httpx.Timeout(connect=10, read=read, write=120, pool=10))


MANIFEST = yaml.safe_load((ROOT / "models.yaml").read_text())
MODELS: dict[str, dict] = MANIFEST["models"]
CATS: dict[str, dict] = MANIFEST["categories"]
EFFORT: dict[str, dict] = MANIFEST.get("effort", {})


def bench_id(mid: str) -> str:
    return f"b-{mid}"


def load_state(name: str) -> dict:
    p = STATE / f"{name}.json"
    return json.loads(p.read_text()) if p.exists() else {}


def save_state(name: str, data: dict) -> None:
    STATE.mkdir(exist_ok=True)
    (STATE / f"{name}.json").write_text(json.dumps(data, indent=2))


def select(sel: str) -> list[str]:
    if sel in CATS:
        return list(CATS[sel]["models"])
    if sel in MODELS:
        return [sel]
    sys.exit(f"unknown category or model: {sel}")


# ---------------------------------------------------------------- cache

def hf_cache_dir(repo: str) -> Path:
    return CACHE / f"models--{repo.replace('/', '--')}"


def cached_files(mid: str) -> list[Path]:
    src = MODELS[mid]["source"]
    if "hf" in src:
        repo, _, tag = src["hf"].partition(":")
        snaps = hf_cache_dir(repo) / "snapshots"
        files = [p for p in snaps.rglob("*.gguf")] if snaps.exists() else []
        if tag:
            files = [p for p in files if tag in p.name or tag in p.parent.name]
        else:
            files = [p for p in files if "mmproj" not in p.name]
        return files
    d = MANUAL / mid
    if "files" in src:                       # externally downloaded (FDM): every file present at full size
        ok = all((d / n).is_file() and (d / n).stat().st_size == s for n, s in src["files"].items())
        return [d / n for n in src["files"]] if ok else []
    return [d / src["model"]] if (d / src["model"]).exists() else []


def is_cached(mid: str) -> bool:
    files = cached_files(mid)
    if not files:
        return False
    src = MODELS[mid]["source"]
    if "ple" in src:
        return (MANUAL / mid / src["ple"]).exists()
    # split models: every shard present
    m = re.search(r"-(\d{5})-of-(\d{5})\.gguf$", files[0].name)
    return not m or len({p.name for p in files}) >= int(m.group(2))


def size_gb(paths: list[Path]) -> float:
    return sum(p.resolve().stat().st_size for p in paths if p.exists()) / 1e9


# ---------------------------------------------------------------- llama-swap config

def model_args(mid: str, cat: str) -> str:
    m, c = MODELS[mid], CATS[cat]
    src = m["source"]
    if "hf" in src:
        load = f"-hf {src['hf']}"
    else:
        d = "${env.HOME}/" + str((MANUAL / mid).relative_to(Path.home()))
        load = f"-m {d}/{src['model']}" + (f" --ple {d}/{src['ple']}" if "ple" in src else "")
    fit = load_state("fit").get(f"{cat}:{mid}", {})
    moe = fit.get("moe_layers", m.get("moe_layers"))
    parts = [load, m.get("flags", "")]
    if moe is not None:
        parts.append(f"--n-cpu-moe {moe}")
    else:
        parts.append("-fitt 1536")          # dense/all-GPU: auto-fit, keep ~1.5 GB free
    parts += [f"-c {c['ctx']} -np 1", "-ctk q8_0 -ctv q8_0", c.get("extra", ""), m.get("sampling", "")]
    return " ".join(p for p in parts if p)


def config_block(cat: str) -> str:
    lines = [f"  # >>> bench:{cat} (generated by bench/bench.py; removed by `bench.py down {cat}`)"]
    for mid in [m for m in CATS[cat]["models"] if is_cached(m)]:   # only downloaded models
        lines += [f'  "{bench_id(mid)}":',
                  f'    name: "bench {cat}: {mid}"',
                  f"    ttl: {BENCH_TTL}",
                  "    cmd: |",
                  "      ${server} ${common}",
                  "      --port ${PORT}"]
        lines += [f"      {chunk}" for chunk in re.split(r" (?=--?[a-z])", model_args(mid, cat), maxsplit=0)]
    lines.append(f"  # <<< bench:{cat}")
    return "\n".join(lines) + "\n"


BLOCK_RE = r"  # >>> bench:{cat} .*?  # <<< bench:{cat}\n"


def write_block(cat: str, block: str | None) -> None:
    text = CONFIG.read_text()
    text = re.sub(BLOCK_RE.format(cat=re.escape(cat)), "", text, flags=re.S)
    if block:
        if "\nmodels:\n" not in text:
            sys.exit("config.yaml: no top-level 'models:' line")
        text = text.replace("\nmodels:\n", "\nmodels:\n" + block, 1)
    shutil.copy(CONFIG, STATE / "config.yaml.bak") if STATE.exists() else None
    CONFIG.write_text(text)


def wait_for_ids(ids: list[str], present: bool, timeout: int = 30) -> None:
    deadline = time.time() + timeout
    with client(30) as c:
        while time.time() < deadline:
            have = {m["id"] for m in c.get("/v1/models").json().get("data", [])}
            if all((i in have) == present for i in ids):
                return
            time.sleep(1)
    sys.exit(f"llama-swap did not {'pick up' if present else 'drop'} {ids} within {timeout}s")


def unload_all() -> None:
    with client(60) as c:
        c.post("/api/models/unload")


# ---------------------------------------------------------------- VRAM sampling

class VramPeak:
    """Samples total GPU memory.used every 100 ms in a background thread."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True)

    def _loop(self) -> None:
        p = subprocess.Popen(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits",
                              "-lms", "100"], stdout=subprocess.PIPE, text=True)
        assert p.stdout
        for line in p.stdout:
            if self._stop.is_set():
                break
            try:
                self.peak = max(self.peak, int(line.strip()))
            except ValueError:
                pass
        p.kill()

    def __enter__(self) -> "VramPeak":
        self._t.start()
        return self

    def __exit__(self, *exc) -> None:
        time.sleep(0.3)
        self._stop.set()


# ---------------------------------------------------------------- inference

def effort_kwargs(mid: str, effort: str) -> dict | None:
    fam = MODELS[mid].get("family", "")
    return EFFORT.get(fam, {}).get(effort)


def chat(c: httpx.Client, mid: str, prompt: str, max_tokens: int, effort: str,
         deadline_s: float, images: list[Path] | None = None) -> dict:
    """Streaming call with a hard wall-clock deadline; closing the stream stops generation."""
    content: list | str = prompt
    if images:
        import base64
        content = [{"type": "text", "text": prompt}] + [
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," +
                                                base64.b64encode(p.read_bytes()).decode()}} for p in images]
    body = {"model": bench_id(mid), "messages": [{"role": "user", "content": content}],
            "max_tokens": max_tokens, "stream": True, "stream_options": {"include_usage": True}}
    kw = effort_kwargs(mid, effort)
    if kw:
        body["chat_template_kwargs"] = kw
    answer, reasoning = [], []
    finish, usage, timings, err = None, {}, {}, None
    t0 = time.monotonic()
    try:
        with c.stream("POST", "/v1/chat/completions", json=body) as r:
            if r.status_code != 200:
                return {"error": f"HTTP {r.status_code}: {r.read().decode(errors='replace')[:500]}",
                        "wall_s": time.monotonic() - t0}
            for line in r.iter_lines():
                if time.monotonic() - t0 > deadline_s:
                    err = f"deadline {deadline_s:.0f}s exceeded"
                    break
                if not line.startswith("data: "):
                    continue
                payload = line[6:].strip()
                if payload == "[DONE]":
                    break
                ch = json.loads(payload)
                usage = ch.get("usage") or usage
                timings = ch.get("timings") or timings
                for choice in ch.get("choices", []):
                    d = choice.get("delta", {})
                    if d.get("content"):
                        answer.append(d["content"])
                    if d.get("reasoning_content"):
                        reasoning.append(d["reasoning_content"])
                    finish = choice.get("finish_reason") or finish
    except httpx.HTTPError as e:
        err = f"{type(e).__name__}: {e}"
    res = {"answer": "".join(answer), "reasoning_chars": len("".join(reasoning)), "finish": finish,
           "completion_tokens": usage.get("completion_tokens"), "prompt_tokens": usage.get("prompt_tokens"),
           "prompt_tok_s": timings.get("prompt_per_second"), "gen_tok_s": timings.get("predicted_per_second"),
           "wall_s": time.monotonic() - t0}
    if "draft_n" in timings:                    # speculative decoding (MTP): acceptance
        res["draft_n"], res["draft_accepted"] = timings.get("draft_n"), timings.get("draft_n_accepted")
    if err:
        res["error"] = err
    return res


# ---------------------------------------------------------------- tasks + grading

FINAL_RE = re.compile(r"^[\s`*_>#]*FINAL[`*_]*\s*:\s*(.+?)[\s`*_]*$", re.M | re.I)
FENCE_RE = re.compile(r"```[\w+.#-]*\n(.*?)```", re.S)
EXACT_SUFFIX = "\n\nWork it out, then end your reply with one last line of the form `FINAL: <answer>` and nothing after it."


def load_tasks(cat: str, path: str | None = None) -> list[dict]:
    data = yaml.safe_load((Path(path) if path else ROOT / "tasks" / f"{cat}.yaml").read_text())
    return data["tasks"]


AGENT_SUFFIX = ("\n\nThe project is in the current directory. Edit the files in place and run the build and "
                "tests yourself until they pass. Do not change the tests. When done, reply with a short summary.")


UI_SUFFIX = ("\n\nThe project folder (current directory) contains BRIEF.md and assets/. Write the site files in this "
             "folder. Preview your work with `./preview.sh`: it serves the folder and saves the judged screenshots to "
             "shots/ (open them with the read tool if you can see images). When done, reply with a short summary.")
UI_DIRECT_SUFFIX = ("\n\nReturn every file you create as a fenced code block whose first line is a comment with the "
                    "file path, e.g. `<!-- index.html -->` or `/* style.css */`. Assets already exist under assets/.")


def build_prompt(task: dict, agent: bool = False) -> str:
    if agent and "ui" in task:
        return task["prompt"].strip() + UI_SUFFIX
    if "ui" in task:
        fx = ROOT / task["ui"]["fixture"]
        extra = "".join(f'\n\n<file path="{f.relative_to(fx)}">\n{f.read_text()}\n</file>' for f in sorted(fx.glob("content/*.md")))
        return task["prompt"].strip() + "\n\n" + (fx / "BRIEF.md").read_text() + extra + UI_DIRECT_SUFFIX
    if agent:                                   # Pi on a fixture: files are on disk, not inlined
        return task.get("agent_prompt", task["prompt"]).strip() + AGENT_SUFFIX
    parts = [f'<file path="{f}">\n{(ROOT / f).read_text(encoding="utf-8")}\n</file>' for f in task.get("files", [])]
    parts.append(task["prompt"].strip())
    if "check" in task and "Return the" not in task["prompt"]:
        parts.append(f"Return the complete `{task['check']['file']}` in one fenced code block.")
    text = "\n\n".join(parts)
    return text + EXACT_SUFFIX if "answer" in task else text


def norm(s: str) -> str:
    return re.sub(r"[\s`*_$]", "", s).strip(".").lower()


def grade_exact(task: dict, answer: str) -> dict:
    m = FINAL_RE.findall(answer or "")
    got = m[-1] if m else ""
    spec = task["answer"]
    if isinstance(spec, dict) and "number" in spec:
        # First number in the FINAL line ("3 servers", "hour 14", "14,250"); stripping letters alone
        # turned "3 servers" into "3ee".
        num = re.search(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", got.replace(",", ""))
        ok = bool(num) and abs(float(num.group()) - spec["number"]) <= spec.get("tol", 1e-9)
    else:
        accepted = spec if isinstance(spec, list) else [spec]
        ok = norm(got) in {norm(str(a)) for a in accepted}
    return {"exact_ok": ok, "final": got[:200]}


def check_files(chk: dict) -> list[str]:
    return [chk["file"], *chk.get("files", [])]


def grade_check(task: dict, answer: str, produced: dict[str, str] | None = None) -> dict:
    """Grade in a FRESH fixture copy. `produced` holds files the agent wrote (Pi harness);
    only the task's own files are taken over, so edits to tests or build files don't count."""
    chk = task["check"]
    fixture = ROOT / chk["fixture"]
    overlay = {f: s for f, s in (produced or {}).items()
               if s is not None and (not (fixture / f).exists() or (fixture / f).read_text() != s)}
    if not overlay:
        blocks = FENCE_RE.findall(answer or "")
        if not blocks:
            return {"check_ok": False, "check_output": "no changed file and no fenced code block in answer"}
        overlay = {chk["file"]: blocks[-1]}
    work = sandbox.copy_fixture(fixture)
    try:
        for rel, src in overlay.items():
            target = work / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(src)
        r = sandbox.run(["bash", "-c", chk["cmd"]], work, timeout=chk.get("timeout", 300),
                        mem=chk.get("mem", "6G"), kvm=chk.get("kvm", False), gui=chk.get("gui", False))
        out = (r.stdout + r.stderr)[-2000:]
        return {"check_ok": r.ok, "check_output": ("TIMEOUT\n" if r.timed_out else "") + out}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def grade_extract(task: dict, answer: str) -> dict:
    blocks = FENCE_RE.findall(answer or "")
    raw = blocks[-1] if blocks else answer
    try:
        got = json.loads(raw)
    except json.JSONDecodeError:
        return {"json_ok": False, "f1": 0.0}

    def fold(x: object) -> str:  # norm() plus accent folding: "Gdańsk" == "Gdansk"
        t = unicodedata.normalize("NFKD", norm(str(x)))
        return "".join(c for c in t if not unicodedata.combining(c))

    def keyset(d: dict) -> set:
        ents = {("E", fold(e.get("name", "")), fold(e.get("type", ""))) for e in d.get("entities", [])}
        rels = {("R", fold(r.get("source", "")), fold(r.get("relation", "")), fold(r.get("target", "")))
                for r in d.get("relations", [])}
        return ents | rels

    g, p = keyset(task["gold"]), keyset(got if isinstance(got, dict) else {})
    tp = len(g & p)
    prec = tp / len(p) if p else 0.0
    rec = tp / len(g) if g else 0.0
    f1 = 2 * prec * rec / (prec + rec) if prec + rec else 0.0
    return {"json_ok": True, "f1": round(f1, 3), "precision": round(prec, 3), "recall": round(rec, 3)}


def judged(task: dict) -> bool:
    return bool(task.get("rubric") or task.get("defects"))


# ---------------------------------------------------------------- Pi harness

PI_RUNTIME = ROOT / ".pi-runtime"
PI_CLI = "/opt/pi/node_modules/@earendil-works/pi-coding-agent/dist/bundle/cli.js"
PI_SOCK = STATE / "pi.sock"
PI_TOOLS_READ = "read,grep,find,ls"
PI_TOOLS_CODE = "read,bash,edit,write,grep,find,ls"
PI_MESSAGE = "Do the task described above."
PI_LAUNCH = (
    "socat TCP-LISTEN:8080,bind=127.0.0.1,fork,reuseaddr UNIX-CONNECT:/run/llm.sock & "
    "for i in $(seq 50); do (exec 3<>/dev/tcp/127.0.0.1/8080) 2>/dev/null && break; sleep 0.1; done; "
    f'exec node {PI_CLI} --mode json --no-session --provider bench "$@"'
)


def pi_agent_dir(work: Path, mid: str, ctx: int, max_tokens: int) -> None:
    """Pi config inside the throwaway work dir. No secrets: the proxy adds the API key."""
    agent = work / ".home/.pi/agent"
    agent.mkdir(parents=True, exist_ok=True)
    model = {"id": bench_id(mid), "name": mid, "contextWindow": ctx, "maxTokens": max_tokens,
             "reasoning": False, "input": ["text", "image"] if MODELS[mid].get("vision") else ["text"]}
    (agent / "models.json").write_text(json.dumps({"providers": {"bench": {
        "baseUrl": "http://127.0.0.1:8080/v1", "api": "openai-completions", "apiKey": "sandbox",
        "compat": {"supportsDeveloperRole": False, "supportsReasoningEffort": False,
                   "maxTokensField": "max_tokens"},
        "models": [model]}}}, indent=2))
    (agent / "settings.json").write_text(json.dumps({"retry": {"provider": {"maxRetries": 0}}}))


def parse_pi_events(stdout: str) -> dict:
    final, tools, errors, stop = "", 0, [], None
    for line in stdout.splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        typ = ev.get("type")
        if typ == "tool_execution_start":
            tools += 1
        elif typ == "message_end" and (ev.get("message") or {}).get("role") == "assistant":
            msg = ev["message"]
            stop = msg.get("stopReason", stop)
            if msg.get("errorMessage"):
                errors.append(str(msg["errorMessage"])[:300])
            text = "".join(b.get("text", "") for b in msg.get("content") or [] if b.get("type") == "text")
            if text.strip():
                final = text
        elif typ in ("extension_error",) or (typ or "").endswith("_error"):
            errors.append(json.dumps(ev)[:300])
    return {"answer": final, "tool_calls": tools, "stop_reason": stop, "pi_errors": errors}


def summarize_calls(log: Path) -> dict:
    calls = [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []
    gen = [c for c in calls if c.get("completion_tokens")]
    denied = [c["denied"] for c in calls if c.get("denied")]
    out_tok = sum(c["completion_tokens"] for c in gen)
    gen_time = sum(c["completion_tokens"] / c["gen_tok_s"] for c in gen if c.get("gen_tok_s"))
    return {"llm_calls": len(gen), "completion_tokens": out_tok,
            "prompt_tokens": max((c.get("prompt_tokens") or 0 for c in gen), default=None),
            "gen_tok_s": round(out_tok / gen_time, 1) if gen_time else None,
            "prompt_tok_s": gen[-1].get("prompt_tok_s") if gen else None,
            "finish": gen[-1].get("finish") if gen else None,
            "length_hits": sum(c.get("finish") == "length" for c in gen), "denied": denied}


def pi_task(proxy: PiProxy, mid: str, cat: str, task: dict, deadline_s: float, log: Path,
            ui_dir: Path | None = None) -> dict:
    meta_cat = CATS[cat]
    chk = task.get("check")
    fix = (chk or task.get("ui") or {}).get("fixture")
    work = sandbox.copy_fixture(ROOT / fix) if fix else Path(tempfile.mkdtemp(prefix="bench-pi-"))
    if "ui" in task:
        shutil.copy(ROOT / "render.py", work / ".render.py")
        (work / "preview.sh").write_text(PREVIEW_SH % json.dumps(task["ui"]["shots"]))
        (work / "preview.sh").chmod(0o755)
    (work / ".home").mkdir(exist_ok=True)
    for rel in (chk or {}).get("hidden", []):        # hidden tests exist only in the grading copy
        h = work / rel
        shutil.rmtree(h) if h.is_dir() else h.unlink(missing_ok=True)
    try:
        pi_agent_dir(work, mid, meta_cat["ctx"], task.get("max_tokens", meta_cat["max_tokens"]))
        args = []
        for img in task.get("images", []):
            shutil.copy(ROOT / img, work / Path(img).name)
            args.append(f"@{Path(img).name}")
        tools = task.get("pi_tools") or meta_cat.get("pi_tools") or (PI_TOOLS_CODE if fix else PI_TOOLS_READ)
        prompt = build_prompt(task, agent=bool(fix))
        proxy.log = log
        r = sandbox.run(["bash", "-c", PI_LAUNCH, "_", "--model", bench_id(mid), "--tools", tools,
                         *args, PI_MESSAGE],
                        work, timeout=int(deadline_s), mem="10G", tasks=1024, gui="ui" in task,
                        binds=[("ro", PI_RUNTIME, "/opt/pi"), ("rw", PI_SOCK, "/run/llm.sock")],
                        env={"PI_OFFLINE": "1", "NO_COLOR": "1"}, stdin=prompt.encode(),
                        keep=64 * 1024 * 1024)
        res = parse_pi_events(r.stdout) | summarize_calls(log) | {"wall_s": r.wall_s}
        if r.timed_out:
            res["error"] = f"deadline {deadline_s:.0f}s exceeded"
        elif r.rc != 0 and not res["answer"]:
            res["error"] = f"pi exit {r.rc}: {r.stderr[-500:]}"
        elif res["pi_errors"] and not res["answer"]:
            res["error"] = "; ".join(res["pi_errors"])[:500]
        if chk:
            res["produced"] = {f: ((work / f).read_text(errors="replace") if (work / f).is_file() else None)
                               for f in check_files(chk)}
        if "ui" in task and ui_dir is not None:
            save_site(work, ui_dir / "site")
        return res
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---------------------------------------------------------------- UI tasks

PREVIEW_SH = """#!/usr/bin/env bash
# Serve this folder and save the judged screenshots to shots/ (same renderer the judge uses).
cat > /tmp/shots.json <<'JSON'
%s
JSON
python3 .render.py "$PWD" /tmp/shots.json "$PWD/shots" && ls -la shots/
"""
SITE_SKIP = {".home", ".cargo", "shots", ".render.py", "preview.sh", "__bench_frame.html"}
EXT_RE = re.compile(r"""(?:(?:src|href)\s*=\s*["']\s*|url\(\s*["']?\s*|@import\s+["']?)(?:https?:)?//(?!127\.0\.0\.1|localhost)""", re.I)


def save_site(work: Path, dst: Path) -> None:
    """Copy what the model built (assets are the fixture's own, linked back in at render time)."""
    dst.mkdir(parents=True, exist_ok=True)
    for p in work.iterdir():
        if p.name in SITE_SKIP:
            continue
        if p.is_dir():
            shutil.copytree(p, dst / p.name, dirs_exist_ok=True, symlinks=False)
        elif p.is_file() and p.stat().st_size < 5_000_000:
            shutil.copy(p, dst / p.name)


def site_from_answer(answer: str, dst: Path) -> None:
    """Direct harness: fenced blocks whose first line names the file."""
    dst.mkdir(parents=True, exist_ok=True)
    for block in FENCE_RE.findall(answer or ""):
        first = block.split("\n", 1)[0]
        m = re.search(r"([\w./-]+\.(?:html|css|js|svg))", first)
        name = m.group(1) if m else ("index.html" if "<html" in block.lower() else None)
        if name and ".." not in name and not name.startswith("/"):
            (dst / name).parent.mkdir(parents=True, exist_ok=True)
            (dst / name).write_text(block if not m else block.split("\n", 1)[1] if "\n" in block else "")


def grade_ui(task: dict, ui_dir: Path) -> dict:
    """Render the saved site in the sandbox; auto score = share of shots rendered without horizontal
    overflow, minus a penalty for external resource references."""
    spec = task["ui"]
    site = ui_dir / "site"
    work = Path(tempfile.mkdtemp(prefix="bench-ui-"))
    try:
        (work / ".home").mkdir()
        shutil.copytree(site, work / "site", dirs_exist_ok=True)
        shutil.copytree(ROOT / spec["fixture"] / "assets", work / "site/assets", dirs_exist_ok=True)
        (work / "shots.json").write_text(json.dumps(spec["shots"]))
        r = sandbox.run(["python3", "/opt/render.py", "/work/site", "/work/shots.json", "/work/shots"], work,
                        timeout=300, gui=True, mem="6G", binds=[("ro", ROOT / "render.py", "/opt/render.py")])
        shots_dst = ui_dir / "shots"
        if (work / "shots").exists():
            shutil.copytree(work / "shots", shots_dst, dirs_exist_ok=True)
        metrics = json.loads((shots_dst / "metrics.json").read_text()) if (shots_dst / "metrics.json").exists() else {}
    finally:
        shutil.rmtree(work, ignore_errors=True)
    external = sorted({m.group(0)[:60] for f in site.rglob("*") if f.suffix in (".html", ".css", ".js")
                       for m in EXT_RE.finditer(f.read_text(errors="replace"))})
    good = sum(1 for s in spec["shots"] if s["name"] in metrics and not metrics[s["name"]].get("error")
               and not metrics[s["name"]].get("overflow_x"))
    auto = good / len(spec["shots"]) - (0.5 if external else 0.0)
    return {"ui_auto": round(max(auto, 0.0), 3), "ui_metrics": metrics, "ui_external": external,
            "ui_dir": str(ui_dir), "ui_render_rc": r.rc}


# ---------------------------------------------------------------- commands

def cmd_list(args) -> None:
    ids = select(args.sel) if args.sel else list(MODELS)
    for mid in ids:
        cats = [c for c, v in CATS.items() if mid in v["models"]]
        files = cached_files(mid)
        state = f"cached {size_gb(files):.1f} GB" if is_cached(mid) else ("partial" if files else "-")
        print(f"{mid:24s} {'LIVE ' if MODELS[mid].get('live') else '     '}{state:18s} {','.join(cats)}")


def pull_one(mid: str) -> None:
    src = MODELS[mid]["source"]
    if is_cached(mid):
        print(f"{mid}: cached")
        return
    free = shutil.disk_usage(CACHE).free / 1e9
    if free < 80:
        sys.exit(f"only {free:.0f} GB free; prune before pulling more")
    if "files" in src:
        print(f"{mid}: waiting for external download (FDM) into {MANUAL / mid}", flush=True)
        return
    print(f"{mid}: downloading …", flush=True)
    if "hf" not in src:
        dst = MANUAL / mid
        dst.mkdir(parents=True, exist_ok=True)
        cmd = ["uvx", "--from", "huggingface_hub", "hf", "download", src["repo"], "--local-dir", str(dst)]
        for pattern in src["include"]:
            cmd += ["--include", pattern]
        subprocess.run(cmd, check=True)
        return
    # A throwaway CPU-only llama-server downloads exactly what -hf resolves to, then exits.
    env = os.environ | {"LLAMA_CACHE": str(CACHE)}
    extra = "--no-mmproj" in MODELS[mid].get("flags", "") and ["--no-mmproj"] or []
    port = 18090
    log = STATE / f"pull-{mid}.log"
    STATE.mkdir(exist_ok=True)
    with log.open("w") as fh:
        p = subprocess.Popen([str(SERVER), "-hf", src["hf"], *extra, "--device", "none", "-c", "512",
                              "--host", "127.0.0.1", "--port", str(port)], stdout=fh, stderr=subprocess.STDOUT, env=env)
    try:
        while True:
            if p.poll() is not None:
                sys.exit(f"{mid}: llama-server exited ({p.returncode}); see {log}")
            try:
                if httpx.get(f"http://127.0.0.1:{port}/health", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(5)
    finally:
        p.terminate()
        p.wait(timeout=60)
    print(f"{mid}: done ({size_gb(cached_files(mid)):.1f} GB)")


def cmd_pull(args) -> None:
    for mid in select(args.sel):
        pull_one(mid)


def cmd_up(args) -> None:
    missing = [m for m in CATS[args.cat]["models"] if not is_cached(m)]
    if missing:
        print(f"not downloaded yet, left out: {missing} (run `up` again once they are)")
    STATE.mkdir(exist_ok=True)
    write_block(args.cat, config_block(args.cat))
    wait_for_ids([bench_id(m) for m in CATS[args.cat]["models"] if is_cached(m)], present=True)
    print(f"bench entries for {args.cat} are live in llama-swap")


def cmd_down(args) -> None:
    write_block(args.cat, None)
    wait_for_ids([bench_id(m) for m in CATS[args.cat]["models"]], present=False)
    print(f"bench entries for {args.cat} removed")


def template_caps(c: httpx.Client, mid: str) -> dict:
    r = c.get(f"/upstream/{bench_id(mid)}/props")
    tpl = r.json().get("chat_template", "") if r.status_code == 200 else ""
    found = sorted(set(re.findall(r"(reasoning_effort|enable_thinking|thinking_budget|reasoning)\b", tpl)))
    levels = re.findall(r"Supported efforts are ([^.]+)\.", tpl)
    return {"template_flags": found, "effort_levels": levels[0] if levels else ""}


def cmd_fit(args) -> None:
    """Per model: load, push a prompt of ~75% of ctx, record peak VRAM and template caps.
    MoE models: step --n-cpu-moe by 2 until the peak sits between target-1.1 GB and target."""
    cat = args.cat
    ctx = CATS[cat]["ctx"]
    src = "".join(p.read_text(errors="replace") for p in sorted((WS / "src/llama.cpp/src").glob("*.cpp")))
    long_prompt = ("Summarise the main components of this code in 5 bullets.\n\n" + src)[: int(ctx * 0.75) * 3]
    for mid in (args.only.split(",") if args.only else CATS[cat]["models"]):
        if not is_cached(mid):
            print(f"{mid}: not downloaded, skipped")
            continue
        key = f"{cat}:{mid}"
        tried: set[int] = set()
        for _ in range(8):
            fit = load_state("fit")
            moe = fit.get(key, {}).get("moe_layers", MODELS[mid].get("moe_layers"))
            unload_all()
            time.sleep(3)
            with VramPeak() as vp, client(1800) as c:
                res = chat(c, mid, long_prompt, 128, "low", 1800)
                caps = template_caps(c, mid)
            fit[key] = {"peak_mib": vp.peak, "moe_layers": moe, "prompt_tokens": res.get("prompt_tokens"),
                        "prompt_tok_s": res.get("prompt_tok_s"), "gen_tok_s": res.get("gen_tok_s"),
                        "error": res.get("error"), **caps}
            save_state("fit", fit)
            print(f"{mid}: peak {vp.peak} MiB, n-cpu-moe={moe}, prompt {res.get('prompt_tokens')} tok "
                  f"@ {res.get('prompt_tok_s')}/s, gen {res.get('gen_tok_s')}/s {res.get('error') or ''}", flush=True)
            if moe is None or args.no_tune:
                break
            tried.add(moe)
            if res.get("error") or vp.peak > VRAM_TARGET_MIB:
                nxt = moe + 2
            elif vp.peak < VRAM_TARGET_MIB - 1100 and moe >= 2 and (moe - 2) not in tried:
                nxt = moe - 2
            else:
                break
            fit[key]["moe_layers"] = nxt
            save_state("fit", fit)
            write_block(cat, config_block(cat))
            time.sleep(4)                       # --watch-config reload
    unload_all()


def cmd_speed(args) -> None:
    cat = args.cat
    depths = [1000, 16000, int(CATS[cat]["ctx"] * 0.7)]
    filler = "".join(p.read_text(errors="replace") for p in sorted((WS / "src/llama.cpp/src").glob("*.cpp")))
    rows = []
    with client(1800) as c:
        for mid in (args.only.split(",") if args.only else CATS[cat]["models"]):
            if not is_cached(mid):
                print(f"{mid}: not downloaded, skipped")
                continue
            chat(c, mid, "hi", 8, "low", 600)                          # swap in first
            for d in depths:
                r = chat(c, mid, "Continue this code with one plausible next function.\n\n" + filler[: d * 3],
                         256, "off" if MODELS[mid].get("family") else "low", 1800)
                rows.append({"model": mid, "depth": r.get("prompt_tokens"), "prompt_tok_s": r.get("prompt_tok_s"),
                             "gen_tok_s": r.get("gen_tok_s"), "draft_n": r.get("draft_n"),
                             "draft_accepted": r.get("draft_accepted"), "error": r.get("error")})
                print(json.dumps(rows[-1]), flush=True)
    sp = load_state("speed")
    done = {r["model"] for r in rows}
    sp[cat] = [r for r in sp.get(cat, []) if r.get("model") not in done] + rows
    save_state("speed", sp)


def label(i: int) -> str:
    return string.ascii_uppercase[i] if i < 26 else f"Z{i}"


def cmd_run(args) -> None:
    cat = args.cat
    meta_cat = CATS[cat]
    models = args.models.split(",") if args.models else meta_cat["models"]
    tasks = load_tasks(cat, args.tasks)
    if args.only:
        keep = set(args.only.split(","))
        tasks = [t for t in tasks if t["id"] in keep]
    if args.repeats is None:
        args.repeats = meta_cat.get("repeats", 2)
    run_dir = ROOT / "results" / f"{datetime.now():%Y%m%d-%H%M}-{args.name or cat}"
    run_dir.mkdir(parents=True)
    raw_path = run_dir / "raw.jsonl"
    text_only = set(meta_cat.get("text_only", []))
    calls_dir = run_dir / "calls"
    with client(None) as c, raw_path.open("a") as raw:
        for mid in models:                                           # one swap per model
            unload_all()                                             # clean VRAM baseline per model
            time.sleep(3)
            proxy = None
            if args.harness == "pi":
                (calls_dir / mid).mkdir(parents=True, exist_ok=True)
                proxy = PiProxy(PI_SOCK, BASE_URL, api_key(), bench_id(mid), None,
                                meta_cat["max_tokens"], calls_dir / mid / "_.jsonl").__enter__()
            for task in tasks:
                if task.get("images") and (mid in text_only or not MODELS[mid].get("vision")):
                    continue
                for rep in range(args.repeats):
                    print(f"{datetime.now():%H:%M:%S} {mid} {task['id']} #{rep}", flush=True)
                    ui_dir = run_dir / "ui" / mid / f"{task['id']}-{rep}" if "ui" in task else None
                    effort = task.get("effort", meta_cat["effort"])
                    max_tok = task.get("max_tokens", meta_cat["max_tokens"])
                    deadline = task.get("deadline", args.deadline)
                    with VramPeak() as vp:
                        if proxy:
                            proxy.kwargs, proxy.max_tokens = effort_kwargs(mid, effort), max_tok
                            res = pi_task(proxy, mid, cat, task, deadline,
                                          calls_dir / mid / f"{task['id']}-{rep}.jsonl", ui_dir)
                        else:
                            res = chat(c, mid, build_prompt(task), max_tok, effort, deadline,
                                       [ROOT / i for i in task.get("images", [])])
                    res["vram_peak_mib"] = vp.peak
                    ans = res.get("answer", "")
                    if "answer" in task:
                        res |= grade_exact(task, ans)
                    if "check" in task:
                        res |= grade_check(task, ans, res.get("produced"))
                    if "gold" in task:
                        res |= grade_extract(task, ans)
                    if "ui" in task:
                        if not proxy:
                            site_from_answer(ans, ui_dir / "site")
                        res |= grade_ui(task, ui_dir)
                    raw.write(json.dumps({"model": mid, "task_id": task["id"], "repeat": rep, **res}) + "\n")
                    raw.flush()
            if proxy:
                proxy.__exit__(None, None, None)
    meta = {"category": cat, "harness": args.harness, "models": models, "repeats": args.repeats, "tasks": [t["id"] for t in tasks],
            "task_file": args.tasks or f"tasks/{cat}.yaml", "ctx": meta_cat["ctx"],
            "max_tokens": meta_cat["max_tokens"], "effort": meta_cat["effort"]}
    (run_dir / "meta.json").write_text(json.dumps(meta, indent=2))
    pack(run_dir)
    print(f"\nDone → {run_dir}")


def pack(run_dir: Path) -> None:
    meta = json.loads((run_dir / "meta.json").read_text())
    tasks = {t["id"]: t for t in load_tasks(meta["category"], str(ROOT / meta["task_file"]))}
    records = [json.loads(line) for line in (run_dir / "raw.jsonl").read_text().splitlines()]
    (run_dir / "judge").mkdir(exist_ok=True)
    key: dict = {}
    rng = random.Random()
    for tid in meta["tasks"]:
        task = tasks[tid]
        if not judged(task):
            continue
        recs = [r for r in records if r["task_id"] == tid]
        rng.shuffle(recs)
        key[tid] = {}
        lines = [f"# Task {tid}", "", "## Prompt", "", task["prompt"].strip(), ""]
        if "ui" in task:
            lines += ["## Brief", "", (ROOT / task["ui"]["fixture"] / "BRIEF.md").read_text().strip(), ""]
        if task.get("files"):
            lines += ["Files given to the model (read them under bench/): " + ", ".join(task["files"]), ""]
        if task.get("rubric"):
            lines += ["## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)", ""]
            lines += [f"{i + 1}. {item}" for i, item in enumerate(task["rubric"])]
        if task.get("defects"):
            lines += ["## Planted defects (score each 1 = found and correctly explained, 0 = not found)", ""]
            lines += [f"{i + 1}. {d}" for i, d in enumerate(task["defects"])]
            lines += ["", "Also count false_positives: claimed defects that are not real."]
        lines += ["", "## Answers", ""]
        for i, r in enumerate(recs):
            lab = label(i)
            key[tid][lab] = {"model": r["model"], "repeat": r["repeat"]}
            lines += [f"### Answer {lab}", ""]
            if "check_ok" in r:
                lines += [f"Automated tests: {'PASS' if r['check_ok'] else 'FAIL'}", "", "```",
                          r.get("check_output", "")[-1500:], "```", ""]
            body = r.get("answer") or f"(no answer: {r.get('error') or 'empty'})"
            if "ui_dir" in r:
                # Copy the shots under judge/ by label: the source path contains the model id.
                src_shots = Path(r["ui_dir"]) / "shots"
                shots = run_dir / "judge" / "shots" / f"{tid}-{lab}"
                shutil.rmtree(shots, ignore_errors=True)
                shots.mkdir(parents=True)
                for s in task["ui"]["shots"]:
                    if (src_shots / (s["name"] + ".png")).exists():
                        shutil.copy2(src_shots / (s["name"] + ".png"), shots / (s["name"] + ".png"))
                lines += ["Screenshots (open every one):"]
                lines += [f"- `{shots / (s['name'] + '.png')}` ({s['width']}px wide{', full page' if s.get('full') else ''})"
                          + ("" if (shots / (s['name'] + '.png')).exists() else " MISSING") for s in task["ui"]["shots"]]
                bad = {k: v for k, v in r.get("ui_metrics", {}).items() if v.get("overflow_x") or v.get("error")}
                lines += [f"Auto checks: overflow/errors {bad or 'none'}; external refs {r.get('ui_external') or 'none'}", ""]
                body = "Model's own summary (do not score the summary, score the screenshots):\n" + body
            lines += [body.strip(), ""]
            for rel, src in (r.get("produced") or {}).items():
                lines += [f"File `{rel}` as left by the model:", "", "```",
                          (src if src is not None else "(missing)")[-12000:], "```", ""]
        (run_dir / "judge" / f"{tid}.md").write_text("\n".join(lines))
    (run_dir / "key.json").write_text(json.dumps(key, indent=2))


def task_score(task: dict, rec: dict, judge: dict | None) -> float | None:
    """0–100 for one answer. Mixed tasks: tests 70 % + rubric 30 %."""
    parts: list[tuple[float, float]] = []
    if "exact_ok" in rec:
        parts.append((1.0, 100.0 * rec["exact_ok"]))
    if "f1" in rec:
        parts.append((1.0, 100.0 * rec["f1"]))
    if judge is not None and task.get("rubric"):
        pct = 100 * sum(judge["items"]) / (2 * len(task["rubric"]))
        parts.append((0.3 if "check_ok" in rec else 0.85 if "ui_auto" in rec else 1.0, pct))
    if judge is not None and task.get("defects"):
        found = sum(judge["items"])
        fp = judge.get("false_positives", 0)
        rec_ = found / len(task["defects"])
        prec = found / (found + fp) if found + fp else 0.0
        parts.append((1.0, 100 * (2 * prec * rec_ / (prec + rec_) if prec + rec_ else 0.0)))
    if "check_ok" in rec:
        parts.append((0.7 if task.get("rubric") else 1.0, 100.0 * rec["check_ok"]))
    if "ui_auto" in rec:
        parts.append((0.15, 100.0 * rec["ui_auto"]))
    if not parts:
        return None
    w = sum(p[0] for p in parts)
    return sum(p[0] * p[1] for p in parts) / w


def cmd_report(args) -> None:
    run_dir = Path(args.run_dir)
    meta = json.loads((run_dir / "meta.json").read_text())
    tasks = {t["id"]: t for t in load_tasks(meta["category"], str(ROOT / meta["task_file"]))}
    raw = [json.loads(line) for line in (run_dir / "raw.jsonl").read_text().splitlines()]
    key = json.loads((run_dir / "key.json").read_text()) if (run_dir / "key.json").exists() else {}
    scores_path = run_dir / "scores.jsonl"
    judge: dict[tuple[str, int, str], dict] = {}
    if scores_path.exists():
        for line in scores_path.read_text().splitlines():
            if line.strip():
                s = json.loads(line)
                who = key[s["task_id"]][s["label"]]
                judge[(who["model"], who["repeat"], s["task_id"])] = s
    per_task: dict[tuple[str, str], list[float]] = defaultdict(list)
    missing_judge = 0
    for r in raw:
        task = tasks[r["task_id"]]
        j = judge.get((r["model"], r["repeat"], r["task_id"]))
        if judged(task) and j is None:
            missing_judge += 1
        sc = task_score(task, r, j)
        if sc is not None:
            per_task[(r["model"], r["task_id"])].append(sc)

    fit = load_state("fit")
    lines = [f"# {meta['category']} — run {run_dir.name}", "",
             f"ctx {meta['ctx']}, max_tokens {meta['max_tokens']}, effort {meta['effort']}, repeats {meta['repeats']}"
             + (f"  **({missing_judge} answers not judged yet)**" if missing_judge else ""), "",
             "| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |",
             "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    ranking = []
    for mid in meta["models"]:
        recs = [r for r in raw if r["model"] == mid]
        tm = {t: st.mean(v) for (m, t), v in per_task.items() if m == mid}
        mean = st.mean(tm.values()) if tm else float("nan")
        sd = st.pstdev(tm.values()) if len(tm) > 1 else 0.0
        worst = min(tm.items(), key=lambda kv: kv[1]) if tm else ("—", float("nan"))
        ex = [r["exact_ok"] for r in recs if "exact_ok" in r]
        ck = [r["check_ok"] for r in recs if "check_ok" in r]
        bad = sum(1 for r in recs if r.get("error") or r.get("finish") == "length" or not (r.get("answer") or "").strip())
        walls = [r["wall_s"] for r in recs if r.get("wall_s")]
        outs = [r["completion_tokens"] for r in recs if r.get("completion_tokens")]
        gens = [r["gen_tok_s"] for r in recs if r.get("gen_tok_s")]
        vram = max((r.get("vram_peak_mib", 0) for r in recs), default=0)
        moe = fit.get(f"{meta['category']}:{mid}", {}).get("moe_layers", MODELS[mid].get("moe_layers"))
        moe = "—" if moe is None else moe
        ranking.append((mean, mid))
        lines.append(
            f"| {mid} | {mean:.1f} ± {sd:.1f} (n={len(tm)}) | {worst[0]} ({worst[1]:.0f}) | "
            f"{f'{sum(ex)}/{len(ex)}' if ex else '—'} | {f'{sum(ck)}/{len(ck)}' if ck else '—'} | {bad}/{len(recs)} | "
            f"{st.median(walls):.0f} | {st.median(outs):.0f} | {st.median(gens):.1f} | {vram} | {moe} |"
            if walls and outs and gens else f"| {mid} | {mean:.1f} | — | — | — | {bad}/{len(recs)} | — | — | — | {vram} | {moe} |")
    lines += ["", "Ranking: " + " > ".join(m for _, m in sorted(ranking, reverse=True)), "",
              "## Per task (mean score)", "", "| Task | " + " | ".join(meta["models"]) + " |",
              "| --- |" + " --- |" * len(meta["models"])]
    for t in meta["tasks"]:
        cells = [f"{st.mean(per_task[(m, t)]):.0f}" if per_task.get((m, t)) else "—" for m in meta["models"]]
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    report = "\n".join(lines)
    (run_dir / "report.md").write_text(report)
    print(report)


def later_categories(cat: str) -> list[str]:
    order = list(CATS)
    return order[order.index(cat) + 1:]


def cmd_prune(args) -> None:
    cat, keep = args.cat, set(args.keep.split(","))
    needed_later = {m for c in later_categories(cat) for m in CATS[c]["models"]}
    winners = set(load_state("winners").values()) if load_state("winners") else set()
    victims = [m for m in CATS[cat]["models"]
               if m not in keep and not MODELS[m].get("live") and m not in needed_later and m not in winners]
    kept_for_later = [m for m in CATS[cat]["models"] if m not in keep and m in needed_later]
    print(f"keep: {sorted(keep)}  kept for later categories: {kept_for_later}")
    for mid in victims:
        files = cached_files(mid) + ([MANUAL / mid] if (MANUAL / mid).exists() else [])
        print(f"{'DELETE' if args.yes else 'would delete'} {mid}: {size_gb([f for f in files if f.is_file()]):.1f} GB")
        if not args.yes:
            continue
        if (MANUAL / mid).exists():
            shutil.rmtree(MANUAL / mid)
        for f in cached_files(mid):
            blob = f.resolve()
            f.unlink()
            if blob != f and blob.exists():
                blob.unlink()
        src = MODELS[mid]["source"]
        if "hf" in src:                     # drop leftovers (mmproj, MTP) once no other model uses the repo
            repo = src["hf"].partition(":")[0]
            users = [m for m in MODELS if m != mid and m not in victims
                     and MODELS[m]["source"].get("hf", "").partition(":")[0] == repo]
            if not users and hf_cache_dir(repo).exists():
                shutil.rmtree(hf_cache_dir(repo))
    if args.yes:
        w = load_state("winners")
        w[cat] = ",".join(sorted(keep))
        save_state("winners", w)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("list"); p.add_argument("sel", nargs="?"); p.set_defaults(f=cmd_list)
    p = sub.add_parser("pull"); p.add_argument("sel"); p.set_defaults(f=cmd_pull)
    for name, fn in (("up", cmd_up), ("down", cmd_down)):
        p = sub.add_parser(name); p.add_argument("cat", choices=list(CATS)); p.set_defaults(f=fn)
    p = sub.add_parser("speed"); p.add_argument("cat", choices=list(CATS)); p.add_argument("--only")
    p.set_defaults(f=cmd_speed)
    p = sub.add_parser("fit"); p.add_argument("cat", choices=list(CATS)); p.add_argument("--only")
    p.add_argument("--no-tune", action="store_true"); p.set_defaults(f=cmd_fit)
    p = sub.add_parser("run"); p.add_argument("cat", choices=list(CATS))
    p.add_argument("--repeats", type=int, default=None, help="default: category repeats or 2"); p.add_argument("--models"); p.add_argument("--only")
    p.add_argument("--tasks"); p.add_argument("--name"); p.add_argument("--deadline", type=float, default=1800)
    p.add_argument("--harness", choices=["pi", "direct"], default="pi",
                   help="pi: Pi agent in the sandbox (default); direct: one streamed chat call")
    p.set_defaults(f=cmd_run)
    p = sub.add_parser("pack"); p.add_argument("run_dir"); p.set_defaults(f=lambda a: pack(Path(a.run_dir)))
    p = sub.add_parser("report"); p.add_argument("run_dir"); p.set_defaults(f=cmd_report)
    p = sub.add_parser("prune"); p.add_argument("cat", choices=list(CATS)); p.add_argument("--keep", required=True)
    p.add_argument("--yes", action="store_true"); p.set_defaults(f=cmd_prune)
    args = ap.parse_args()
    args.f(args)


if __name__ == "__main__":
    main()
