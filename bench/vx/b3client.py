# B3 client (B2 client plus a /metrics snapshot around each request): stdlib only (runs inside the sandbox). Streams /v1/chat/completions, greedy, 256 tokens.
import json, os, sys, time, urllib.request
U = "http://127.0.0.1:8092/v1/chat/completions"
def metrics():
    try: t = urllib.request.urlopen("http://127.0.0.1:8092/metrics", timeout=30).read().decode()
    except Exception as e: return {"error": str(e)}
    m = {}
    for l in t.splitlines():
        if l and l[0] != "#":
            k, _, v = l.rpartition(" ")
            try: m[k] = float(v)
            except ValueError: pass
    return m
def run(text):
    a = metrics(); r = run1(text); b = metrics()
    r["metrics_delta"] = {k: v - a.get(k, 0) for k, v in b.items() if isinstance(v, float) and v != a.get(k, 0)}
    return r
def run1(text):
    body = json.dumps({"model": "m", "messages": [{"role": "user", "content": text}], "max_tokens": 256,
                       "temperature": 0.0, "stream": True, "stream_options": {"include_usage": True}}).encode()
    req = urllib.request.Request(U, body, {"Content-Type": "application/json"})
    t0 = time.time(); first = None; n = 0; out = []; usage = None
    with urllib.request.urlopen(req, timeout=1800) as r:
        for line in r:
            line = line.strip()
            if not line.startswith(b"data:") or line == b"data: [DONE]": continue
            d = json.loads(line[5:])
            if d.get("usage"): usage = d["usage"]
            for ch in d.get("choices", []):
                piece = (ch.get("delta") or {}).get("content")
                if piece:
                    if first is None: first = time.time()
                    out.append(piece); n += 1
    t1 = time.time()
    toks = (usage or {}).get("completion_tokens") or n
    dec = (toks - 1) / (t1 - first) if first and t1 > first and toks > 1 else 0
    return {"text": "".join(out), "ttft_s": round((first or t1) - t0, 2), "gen_n": toks, "gen_tok_s": round(dec, 1),
            "prompt_n": (usage or {}).get("prompt_tokens")}
ps = json.load(open(sys.argv[1])); res = []
run("hi")
for p in ps:
    rs = [run(p["text"]) for _ in range(int(os.environ.get("REPS", "2")))]
    if min(r["gen_n"] for r in rs) < 2: sys.exit("ABORT: empty answer on " + p["domain"] + ", see the serve log")
    best = max(rs, key=lambda x: x["gen_tok_s"])
    res.append({"domain": p["domain"], **best, "first_tok_s": rs[0]["gen_tok_s"], "repeat_same": rs[0]["text"] == rs[-1]["text"]})
    print(f"{p['domain']:8} {best['gen_tok_s']:6.1f} tok/s  ttft {best['ttft_s']}s  prompt {best['prompt_n']}  gen {best['gen_n']}  first {rs[0]['gen_tok_s']}  repeat_same {rs[0]['text']==rs[-1]['text']}", flush=True)
json.dump(res, open(sys.argv[2], "w"), indent=1)
