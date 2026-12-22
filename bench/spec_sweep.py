#!/usr/bin/env python3
"""VoltaXceed plan, Track A: speculative-decoding sweep for Qwen4-35B-A3B in llama.cpp.

Starts llama-server directly on its own port (llama-swap must have nothing loaded), once per
config, and runs the same greedy prompts per domain (code, json, prose, plus a 16K-token code
prompt). Reports decode tok/s, draft acceptance and peak VRAM, and checks that every
speculative output equals the no-speculation output token for token (lossless gate).

Usage: uv run spec_sweep.py [--configs base,mtp3,...] [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import subprocess
import threading
import time
from pathlib import Path

import httpx

WS = Path(__file__).resolve().parent.parent
SERVER = WS / "src/llama.cpp/build/bin/llama-server"
PORT = 8091
VRAM_LIMIT_MIB = 14800

BASE = ("--host 127.0.0.1 --offline --jinja -fa on --threads 8 -hf unsloth/Qwen4-35B-A3B-GGUF:UD-Q4_K_XL "
        "--load-mode mmap --lazy-mode on -ot per_layer_token_embd=CPU --no-mmproj -c 131072 -np 1 "
        "-ctk q8_0 -ctv q8_0")

# name -> (extra flags, starting n-cpu-moe)
CONFIGS = {
    "base": ("", 25),
    "base27": ("", 27),              # control: same CPU/GPU split as the MTP configs
    "base27b": ("", 27),             # control: repeat, to see run-to-run determinism
    "mtp3": ("--spec-type draft-mtp --spec-draft-n-max 3", 27),
    "mtp4": ("--spec-type draft-mtp --spec-draft-n-max 4", 27),
    "mtp6": ("--spec-type draft-mtp --spec-draft-n-max 6", 27),
    "mtp8": ("--spec-type draft-mtp --spec-draft-n-max 8", 27),
    # A2: RadixArk DFlash2 block drafter (5 layers, block 8), converted with convert_hf_to_gguf.py
    "dflash7": (f"--spec-type draft-dflash2 -md {WS}/models/manual/qwen4-dflash2/qwen4-dflash2-bf16.gguf --spec-draft-n-max 7", 27),
    # A3: n-gram drafting alone and combined with MTP
    "ngram": ("--spec-type ngram-mod", 25),
    "mtp4ng": ("--spec-type draft-mtp,ngram-mod --spec-draft-n-max 4", 27),
    # A4: free VRAM so more expert layers stay on the GPU (smaller ubatch, q8 draft KV)
    "mtp4ub": ("--spec-type draft-mtp --spec-draft-n-max 4 -ub 256 -ctkd q8_0 -ctvd q8_0", 25),
    "dflash4": (f"--spec-type draft-dflash2 -md {WS}/models/manual/qwen4-dflash2/qwen4-dflash2-bf16.gguf --spec-draft-n-max 4", 27),
}


def prompts() -> list[tuple[str, str]]:
    src = WS / "src/llama.cpp/src"
    code_ctx = "".join(p.read_text(errors="replace") for p in sorted(src.glob("*.cpp")))[: 16000 * 3]
    return [
        ("code", "Write a Python function `merge_intervals(intervals)` that merges overlapping intervals, with a docstring and 5 doctest examples. Output only the code."),
        ("code", "Write a Rust struct `RingBuffer<T>` with new, push, pop, len and is_empty, plus unit tests. Output only the code."),
        ("json", "Return a JSON array of 12 objects for fictional employees with fields id, name, department, salary, start_date (ISO), skills (array of 3 strings). Output only JSON."),
        ("json", "Convert this to a JSON object with nested fields: server host 127.0.0.1 port 8080, tls off, three upstreams (name, url, weight 1-3), logging level info to file /var/log/app.log rotated daily keep 7. Output only JSON."),
        ("prose", "Explain in about 200 words why speculative decoding speeds up LLM inference and when it does not help."),
        ("prose", "Write a short story of about 200 words about a lighthouse keeper who finds a message in a bottle."),
        ("code16k", "Continue this code with one plausible next function.\n\n" + code_ctx),
    ]


def edit_prompts() -> list[tuple[str, str]]:
    """A3: edits where most of the output repeats the input (where n-gram drafting should help)."""
    src = (WS / "bench/sandbox.py").read_text().splitlines()[:90]
    body = "\n".join(src)
    return [
        ("edit", "Rename every occurrence of the identifier `cmd` to `argv` in this file and return the complete file, nothing else.\n\n```python\n" + body + "\n```"),
        ("edit", "Add a one-line comment above every function definition in this file describing what it does, and return the complete file, nothing else.\n\n```python\n" + body + "\n```"),
    ]


class VramPeak:
    def __enter__(self):
        self.peak, self._stop = 0, False
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()
        return self

    def _run(self):
        while not self._stop:
            try:
                out = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"], text=True)
                self.peak = max(self.peak, int(out.split()[0]))
            except Exception:
                pass
            time.sleep(0.25)

    def __exit__(self, *a):
        self._stop = True
        self._t.join()


def start(extra: str, ncmoe: int, log: Path) -> subprocess.Popen:
    cmd = [str(SERVER), *shlex.split(BASE), "--port", str(PORT), "--n-cpu-moe", str(ncmoe), *shlex.split(extra)]
    env = {**os.environ, "LLAMA_CACHE": str(WS / "models")}
    proc = subprocess.Popen(cmd, stdout=log.open("w"), stderr=subprocess.STDOUT, env=env)
    for _ in range(600):
        if proc.poll() is not None:
            raise RuntimeError(f"server exited ({proc.returncode}); see {log}")
        try:
            if httpx.get(f"http://127.0.0.1:{PORT}/health", timeout=2).status_code == 200:
                return proc
        except httpx.HTTPError:
            pass
        time.sleep(1)
    proc.kill()
    raise RuntimeError("server did not become healthy")


def run_prompt(c: httpx.Client, text: str) -> dict:
    body = {"messages": [{"role": "user", "content": text}], "max_tokens": 256, "temperature": 0.0, "top_k": 1,
            "seed": 1, "chat_template_kwargs": {"enable_thinking": False, "reasoning_effort": "off"}}
    t0 = time.time()
    r = c.post(f"http://127.0.0.1:{PORT}/v1/chat/completions", json=body)
    r.raise_for_status()
    d = r.json()
    tm = d.get("timings", {})
    return {"text": d["choices"][0]["message"].get("content") or "", "wall_s": round(time.time() - t0, 2),
            "prompt_n": tm.get("prompt_n"), "prompt_tok_s": round(tm.get("prompt_per_second") or 0, 1),
            "gen_n": tm.get("predicted_n"), "gen_tok_s": round(tm.get("predicted_per_second") or 0, 1),
            "draft_n": tm.get("draft_n"), "draft_accepted": tm.get("draft_n_accepted")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", default=",".join(CONFIGS))
    ap.add_argument("--runs", type=int, default=2, help="runs per prompt, best kept (use 1 for n-gram: its cache sees earlier runs)")
    ap.add_argument("--out", default=str(WS / "bench/results" / time.strftime("%Y%m%d-%H%M-spec-a1")))
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    ps = prompts() + edit_prompts()
    results: dict[str, dict] = {}
    for name in args.configs.split(","):
        extra, ncmoe = CONFIGS[name]
        while True:
            print(f"== {name}: n-cpu-moe {ncmoe}", flush=True)
            proc = start(extra, ncmoe, out / f"server-{name}.log")
            try:
                with VramPeak() as vp, httpx.Client(timeout=1800) as c:
                    run_prompt(c, "hi")                                   # warm-up
                    rows = []
                    for dom, text in ps:
                        best = None
                        for _ in range(args.runs):                        # best of N after warm-up
                            r = run_prompt(c, text)
                            if best is None or r["gen_tok_s"] > best["gen_tok_s"]:
                                best = r
                        rows.append({"domain": dom, **best})
                        print(f"  {dom:8} {best['gen_tok_s']:6.1f} tok/s  prompt {best['prompt_n']} @ {best['prompt_tok_s']}/s"
                              f"  draft {best['draft_accepted']}/{best['draft_n']}", flush=True)
            finally:
                proc.terminate()
                proc.wait(30)
                time.sleep(3)
            if vp.peak > VRAM_LIMIT_MIB and ncmoe < 40:
                print(f"  peak {vp.peak} MiB > {VRAM_LIMIT_MIB}: retry with n-cpu-moe {ncmoe + 2}", flush=True)
                ncmoe += 2
                continue
            results[name] = {"flags": extra, "n_cpu_moe": ncmoe, "vram_peak_mib": vp.peak, "rows": rows}
            print(f"  peak VRAM {vp.peak} MiB", flush=True)
            break
        (out / "results.json").write_text(json.dumps(results, indent=2))

    # Lossless gate and summary
    base = results.get("base")
    lines = ["| Config | n-cpu-moe | VRAM MiB | " + " | ".join(f"{d} tok/s" for d, _ in ps) + " | accept % | identical to base |",
             "| --- | --- | --- | " + " | ".join("---" for _ in ps) + " | --- | --- |"]
    for name, r in results.items():
        dn = sum(x["draft_n"] or 0 for x in r["rows"])
        da = sum(x["draft_accepted"] or 0 for x in r["rows"])
        same = "—" if not base or name == "base" else \
            f"{sum(a['text'] == b['text'] for a, b in zip(r['rows'], base['rows']))}/{len(ps)}"
        lines.append(f"| {name} | {r['n_cpu_moe']} | {r['vram_peak_mib']} | " +
                     " | ".join(f"{x['gen_tok_s']}" for x in r["rows"]) +
                     f" | {round(100 * da / dn, 1) if dn else '—'} | {same} |")
    (out / "report.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
