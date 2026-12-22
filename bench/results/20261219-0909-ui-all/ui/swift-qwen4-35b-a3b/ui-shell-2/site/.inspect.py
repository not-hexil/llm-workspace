"""Layout/geometry inspector: dumps bounding boxes, overflow, palette, and region stats."""
import base64, http.server, json, os, socket, subprocess, sys, threading, time
from functools import partial

site = "/work"; out = "/work/inspect"; os.makedirs(out, exist_ok=True)
handler = partial(http.server.SimpleHTTPRequestHandler, directory=site)
handler.log_message = lambda *a: None
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 8011), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()

prof = "/tmp/ff-profile2"; os.makedirs(prof, exist_ok=True)
with open(f"{prof}/user.js", "w") as f:
    for k, v in {"browser.shell.checkDefaultBrowser": "false", "datareporting.policy.dataSubmissionEnabled": "false",
                 "toolkit.telemetry.enabled": "false", "app.update.enabled": "false", "marionette.port": "2829",
                 "layout.css.devPixelsPerPx": '"1.0"', "ui.prefersReducedMotion": "1", "network.proxy.type": "0"}.items():
        f.write(f'user_pref("{k}", {v});\n')
ff = subprocess.Popen(["firefox", "--headless", "--marionette", "--no-remote", "--profile", prof],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

class Marionette:
    def __init__(self):
        for _ in range(150):
            try:
                self.s = socket.create_connection(("127.0.0.1", 2829), timeout=60); break
            except OSError: time.sleep(0.2)
        else: raise SystemExit("no marionette")
        self.buf, self.id = b"", 0; self._read()
    def _read(self):
        while b":" not in self.buf: self.buf += self.s.recv(65536)
        n, _, rest = self.buf.partition(b":"); n = int(n)
        while len(rest) < n: rest += self.s.recv(1 << 20)
        self.buf = rest[n:]; return json.loads(rest[:n])
    def cmd(self, name, params=None):
        self.id += 1
        body = json.dumps([0, self.id, name, params or {}]).encode()
        self.s.sendall(str(len(body)).encode() + b":" + body)
        while True:
            msg = self._read()
            if msg[0] == 1 and msg[1] == self.id:
                if msg[2]: raise RuntimeError(f"{name}: {msg[2]}")
                return msg[3]

m = Marionette()
m.cmd("WebDriver:NewSession", {"capabilities": {"alwaysMatch": {"acceptInsecureCerts": True}}})
m.cmd("WebDriver:Navigate", {"url": "about:blank"})
m.cmd("WebDriver:SetWindowRect", {"width": 1920, "height": 1080})
inner = m.cmd("WebDriver:ExecuteScript", {"script": "return [innerWidth,innerHeight]", "args": []})["value"]
dw, dh = 1920 - inner[0], 1080 - inner[1]
m.cmd("WebDriver:SetWindowRect", {"width": 1920 + dw, "height": 1080 + dh})

SEL = ["#rail","#topbar","#stage","#clockwrap","#clock","#arch","#plaque","#gearcluster","#biggear",
       "#dash","#mediacard","#syscard","#caltag","#notifs","#cal","#gauges","#tbdate","#wordmark",
       ".wordmark","#ws","#tray","#art","#sigil"]

SCRIPT = """
const box = s => { const e=document.querySelector(s); if(!e) return null;
  const r=e.getBoundingClientRect(); return [Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)]; };
const sels = %s;
const out = {boxes:{}}; for (const s of sels) out.boxes[s]=box(s);
// text overflow check
out.over = [...document.querySelectorAll('*')].filter(e=>e.scrollWidth>e.clientWidth+2 && e.clientWidth>0)
  .map(e=>e.tagName+'.'+e.className+' '+e.scrollWidth+'>'+e.clientWidth).slice(0,20);
out.vover = [...document.querySelectorAll('#dash *, #topbar *, #rail *')].filter(e=>e.scrollHeight>e.clientHeight+2)
  .map(e=>(e.id||e.className)+' '+e.scrollHeight+'>'+e.clientHeight).slice(0,20);
const cs = getComputedStyle(document.documentElement);
out.pal = ['--h','--h2','--sat','--acc','--s1','--scrimA'].map(k=>k+'='+cs.getPropertyValue(k).trim());
out.lum = document.getElementById('wall').naturalWidth;
out.nsvg = document.querySelectorAll('#clock *').length;
out.zero = [...document.querySelectorAll('.mi, .dot, .dotp, .pip, .knob, .rule')]
  .filter(e=>!e.clientHeight).map(e=>(e.className||e.tagName)+':'+JSON.stringify(e.textContent.trim().slice(0,12))+' '+JSON.stringify(e.getBoundingClientRect().toJSON())).slice(0,12);
out.cal = (()=>{const c=document.getElementById('cal');const r=c.getBoundingClientRect();
  const cells=[...c.children].slice(0,9).map(e=>[Math.round(e.getBoundingClientRect().width),Math.round(e.getBoundingClientRect().height)]);
  return {box:[Math.round(r.x),Math.round(r.y),Math.round(r.width),Math.round(r.height)],cells};})();
return out;
""" % json.dumps(SEL)

for w, q in [(1,"wall=1&time=21:47"), (2,"wall=2&time=07:05"), (3,"wall=3&time=12:30")]:
    m.cmd("WebDriver:Navigate", {"url": f"http://127.0.0.1:8011/index.html?{q}"})
    time.sleep(2.6)
    r = m.cmd("WebDriver:ExecuteScript", {"script": SCRIPT, "args": []})["value"]
    print("=== wall", w, json.dumps(r, indent=1))
    png = m.cmd("WebDriver:TakeScreenshot", {"full": False})["value"]
    open(f"{out}/w{w}.png","wb").write(base64.b64decode(png))
try: m.cmd("Marionette:Quit")
except Exception: pass
ff.kill(); srv.shutdown()