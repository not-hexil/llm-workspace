# Quality-gate client: stdlib only. qclient.py <prompts.json> <out.json>. Greedy, thinking off, one pass.
# Env: QURL (base URL), QMODEL, QKEY (optional bearer key).
import json, os, sys, time, urllib.request
U = os.environ.get("QURL", "http://127.0.0.1:8092") + "/v1/chat/completions"
H = {"Content-Type": "application/json"}
if os.environ.get("QKEY"): H["Authorization"] = "Bearer " + os.environ["QKEY"]
out = []
for p in json.load(open(sys.argv[1])):
    body = json.dumps({"model": os.environ.get("QMODEL", "m"), "messages": [{"role": "user", "content": p["text"]}],
                       "max_tokens": 4096, "temperature": 0.0, "chat_template_kwargs": {"enable_thinking": False}}).encode()
    t = time.time(); r = json.load(urllib.request.urlopen(urllib.request.Request(U, body, H), timeout=900)); t = time.time() - t
    c = r["choices"][0]; n = r["usage"]["completion_tokens"]
    if n < 2: sys.exit("ABORT: empty answer on " + p["id"])
    out.append({"id": p["id"], "text": c["message"]["content"], "finish": c["finish_reason"], "gen_n": n, "wall_s": round(t, 2)})
    print(f"{p['id']:22} {n:5} tok {t:6.1f}s {c['finish_reason']}", flush=True)
json.dump(out, open(sys.argv[2], "w"), indent=1)
