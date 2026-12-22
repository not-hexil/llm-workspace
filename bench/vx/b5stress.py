# Speed prompts first (b3client.py), then a memory / recovery stress on the same server. stdlib only.
import glob, json, os, subprocess, sys, threading, time, urllib.request
H = os.path.dirname(os.path.abspath(__file__)); U = "http://127.0.0.1:8092/v1/chat/completions"
if subprocess.run([sys.executable, H + "/b3client.py", *sys.argv[1:]]).returncode: sys.exit("ABORT: speed part failed")
low = [10**9]; stop = threading.Event()
def watch():
    while not stop.wait(0.3):
        try: low[0] = min(low[0], int(subprocess.run(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], capture_output=True, text=True).stdout.split()[0]))
        except Exception: pass
threading.Thread(target=watch, daemon=True).start()
src = "".join(open(f, errors="replace").read() for f in sorted(glob.glob(H + "/../../src/serve/*.cpp")))
def ask(text, n, temp, drop=False):
    b = {"model": "m", "messages": [{"role": "user", "content": text}], "max_tokens": n, "temperature": temp, "stream": drop}
    r = urllib.request.Request(U, json.dumps(b).encode(), {"Content-Type": "application/json"})
    t = time.time()
    with urllib.request.urlopen(r, timeout=400) as f:
        if drop:
            for _ in range(20): f.readline()
            return "dropped", 0, 0, time.time() - t
        d = json.load(f)
    u = d["usage"]; return d["choices"][0]["message"]["content"] or "", u["prompt_tokens"], u["completion_tokens"], time.time() - t
bad = 0
def step(name, *a, **k):
    global bad
    try:
        x, p, c, s = ask(*a, **k); ok = len(x) > 1
        print(f"stress {name:14} {'ok  ' if ok else 'EMPTY'} prompt {p} gen {c} {s:.1f}s  min free VRAM {low[0]} MiB", flush=True)
    except Exception as e: ok = False; print(f"stress {name:14} FAIL {str(e)[:160]}", flush=True)
    bad += not ok
ratio = 3.2
x = ask(src[:32000], 2, 0.0); ratio = 32000 / x[1]
L = lambda tok, off: "Review this code. List the three worst problems.\n" + src[off:off + int(tok * ratio)]
step("long-55k", L(55000, 0), 600, 1.0)
step("short-sampled", "Write a C ring buffer with tests.", 900, 1.0)
step("drop", "Tell a long story about a lighthouse.", 900, 1.0, drop=True)
step("after-drop", "What is 17*23? Answer with the number.", 60, 1.0)
step("long-55k-b", L(55000, 90000), 600, 1.0)
step("mid-20k", L(20000, 40000), 600, 1.0)
step("after-all", "List five prime numbers above 100.", 100, 1.0)
stop.set(); print(f"STRESS {'PASS' if not bad else 'FAIL %d' % bad}, min free VRAM {low[0]} MiB")
