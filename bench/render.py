"""Render UI task output to screenshots INSIDE the sandbox (no network except loopback).

Usage (in sandbox): python3 /opt/render.py <site_dir> <shots.json> <out_dir>
Serves site_dir on http://127.0.0.1:8000, drives headless Firefox over Marionette, and for each shot
writes <out_dir>/<name>.png plus metrics.json (horizontal overflow, missing page, JS errors).
"""
import base64, http.server, json, os, socket, subprocess, sys, threading, time
from functools import partial

site, shots_file, out = sys.argv[1], sys.argv[2], sys.argv[3]
os.makedirs(out, exist_ok=True)
shots = json.load(open(shots_file))

handler = partial(http.server.SimpleHTTPRequestHandler, directory=site)
handler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8000), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

prof = "/tmp/ff-profile"
os.makedirs(prof, exist_ok=True)
with open(f"{prof}/user.js", "w") as f:
    for k, v in {"browser.shell.checkDefaultBrowser": "false", "datareporting.policy.dataSubmissionEnabled": "false",
                 "toolkit.telemetry.enabled": "false", "browser.startup.homepage_override.mstone": '"ignore"',
                 "app.update.enabled": "false", "marionette.port": "2828", "layout.css.devPixelsPerPx": '"1.0"',
                 "ui.prefersReducedMotion": "1", "network.proxy.type": "0"}.items():
        f.write(f'user_pref("{k}", {v});\n')
ff = subprocess.Popen(["firefox", "--headless", "--marionette", "--no-remote", "--profile", prof],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Marionette:
    def __init__(self):
        for _ in range(150):
            try:
                self.s = socket.create_connection(("127.0.0.1", 2828), timeout=60)
                break
            except OSError:
                time.sleep(0.2)
        else:
            raise SystemExit("firefox marionette did not start")
        self.buf, self.id = b"", 0
        self._read()

    def _read(self):
        while b":" not in self.buf:
            self.buf += self.s.recv(65536)
        n, _, rest = self.buf.partition(b":")
        n = int(n)
        while len(rest) < n:
            rest += self.s.recv(1 << 20)
        self.buf = rest[n:]
        return json.loads(rest[:n])

    def cmd(self, name, params=None):
        self.id += 1
        body = json.dumps([0, self.id, name, params or {}]).encode()
        self.s.sendall(str(len(body)).encode() + b":" + body)
        while True:
            msg = self._read()
            if msg[0] == 1 and msg[1] == self.id:
                if msg[2]:
                    raise RuntimeError(f"{name}: {msg[2]}")
                return msg[3]


m = Marionette()
m.cmd("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": True}}})
FRAME = """<!doctype html><meta charset=utf-8>
<style>html,body{margin:0;background:#000}iframe{border:0;display:block}</style>
<iframe id=f width=%d height=%d src="%s"></iframe>"""
metrics = {}
for shot in shots:
    w, h = shot["width"], shot["height"]
    page = shot.get("page", "index.html")
    if not os.path.exists(os.path.join(site, page)):
        metrics[shot["name"]] = {"error": f"missing {page}"}
        continue
    url = f"http://127.0.0.1:8000/{page}" + (f"?{shot['query']}" if shot.get("query") else "")
    framed = w < 600                       # Firefox windows can't go below ~500 px: use an iframe viewport
    m.cmd("WebDriver:Navigate", {"url": "about:blank"})
    win_w = max(w, 800) if framed else w
    m.cmd("WebDriver:SetWindowRect", {"width": win_w, "height": h})
    inner = m.cmd("WebDriver:ExecuteScript", {"script": "return [window.innerWidth, window.innerHeight]", "args": []})["value"]
    dw, dh = win_w - inner[0], h - inner[1]
    m.cmd("WebDriver:SetWindowRect", {"width": win_w + dw, "height": h + dh})
    if framed:
        with open(os.path.join(site, "__bench_frame.html"), "w") as f:
            f.write(FRAME % (w, h, url))
        m.cmd("WebDriver:Navigate", {"url": "http://127.0.0.1:8000/__bench_frame.html"})
    else:
        m.cmd("WebDriver:Navigate", {"url": url})
    time.sleep(shot.get("wait", 2.5))   # let fonts, images, canvas work and entrance animations settle
    doc = "document.getElementById('f').contentDocument" if framed else "document"
    info = m.cmd("WebDriver:ExecuteScript", {"script": f"""
        const D = {doc}; const d = D.documentElement; const win = D.defaultView;
        return {{inner: win.innerWidth, scroll: d.scrollWidth, height: d.scrollHeight,
                fonts: D.fonts ? D.fonts.status : null}};""", "args": []})["value"]
    if framed:
        full_h = min(info["height"], 12000) if shot.get("full") else h
        m.cmd("WebDriver:ExecuteScript", {"script": f"document.getElementById('f').height = {full_h}", "args": []})
        m.cmd("WebDriver:SetWindowRect", {"width": win_w + dw, "height": full_h + dh})
        time.sleep(0.5)
        el = m.cmd("WebDriver:FindElement", {"using": "css selector", "value": "#f"})["value"]
        png = m.cmd("WebDriver:TakeScreenshot", {"id": list(el.values())[0], "full": False})["value"]
    else:
        png = m.cmd("WebDriver:TakeScreenshot", {"full": bool(shot.get("full"))})["value"]
    with open(os.path.join(out, shot["name"] + ".png"), "wb") as f:
        f.write(base64.b64decode(png))
    info["overflow_x"] = info["scroll"] > info["inner"] + 1
    metrics[shot["name"]] = info
if os.path.exists(os.path.join(site, "__bench_frame.html")):
    os.remove(os.path.join(site, "__bench_frame.html"))
json.dump(metrics, open(os.path.join(out, "metrics.json"), "w"), indent=1)
frame = os.path.join(site, "__bench_frame.html")
if os.path.exists(frame):
    os.remove(frame)
try:
    m.cmd("Marionette:Quit")
except Exception:
    pass
ff.kill()
srv.shutdown()
print(json.dumps(metrics))
