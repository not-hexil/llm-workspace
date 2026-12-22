/* ── Horologium · runtime ─────────────────────────────────────────────── */
const NS = "http://www.w3.org/2000/svg";
const $ = s => document.querySelector(s);
const el = (t, a = {}, p) => { const n = document.createElementNS(NS, t);
  for (const k in a) n.setAttribute(k, a[k]); if (p) p.appendChild(n); return n; };
const RAD = Math.PI / 180;
const polar = (cx, cy, r, deg) => [cx + r * Math.sin(deg * RAD), cy - r * Math.cos(deg * RAD)];
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
const ROMAN = ["I","II","III","IIII","V","VI","VII","VIII","IX","X","XI","XII"];

/* ── 1. time + wallpaper selection ─────────────────────────────────────── */
const Q = new URLSearchParams(location.search);
const wall = ["1","2","3"].includes(Q.get("wall")) ? Q.get("wall") : "1";
const frozen = /^(\d{1,2}):(\d{2})$/.exec(Q.get("time") || "");
const now = new Date();
let H = frozen ? +frozen[1] : now.getHours();
let M = frozen ? +frozen[2] : now.getMinutes();
let SEC = frozen ? 0 : now.getSeconds();

/* ── 2. palette from wallpaper pixels ──────────────────────────────────── */
function derivePalette(img) {
  const W = 72, Hh = 41, c = document.createElement("canvas");
  c.width = W; c.height = Hh;
  const x = c.getContext("2d", { willReadFrequently: true });
  x.drawImage(img, 0, 0, W, Hh);
  const d = x.getImageData(0, 0, W, Hh).data;
  const hist = new Float64Array(36), satW = new Float64Array(36), hx = new Float64Array(36);
  let lum = 0, n = 0, total = 0;
  for (let i = 0; i < d.length; i += 4) {
    const r = d[i] / 255, g = d[i + 1] / 255, b = d[i + 2] / 255;
    const L = .2126 * r + .7152 * g + .0722 * b; lum += L; n++;
    const mx = Math.max(r, g, b), mn = Math.min(r, g, b), dl = mx - mn;
    const s = mx ? dl / mx : 0;
    let h = 0;
    if (dl > 1e-4) {
      if (mx === r) h = ((g - b) / dl + 6) % 6;
      else if (mx === g) h = (b - r) / dl + 2;
      else h = (r - g) / dl + 4;
      h *= 60;
    }
    const w = s * s * (.30 + .70 * L);
    const bin = ((Math.floor(h / 10) % 36) + 36) % 36;
    hist[bin] += w; satW[bin] += w * s; hx[bin] += w * h; total += w;
  }
  let best = 0;
  for (let i = 1; i < 36; i++) if (hist[i] > hist[best]) best = i;
  // refine primary hue with a weighted circular mean over neighbouring bins
  let sx = 0, sy = 0, sw = 0, ss = 0;
  for (let k = -2; k <= 2; k++) {
    const b = (best + k + 36) % 36, w = hist[b];
    if (w < 1e-6) continue;
    const h = hx[b] / w;
    sx += w * Math.sin(h * RAD); sy += w * Math.cos(h * RAD); sw += w; ss += satW[b];
  }
  const hue = ((Math.atan2(sx, sy) / RAD) + 360) % 360;
  const sat = clamp((sw ? ss / sw : .5) * 100, 44, 78);
  // secondary hue: strongest cluster far from the primary
  let second = -1, bw = 0;
  for (let i = 0; i < 36; i++) {
    const dist = Math.min(Math.abs(i * 10 - hue), 360 - Math.abs(i * 10 - hue));
    if (dist < 70) continue;
    if (hist[i] > bw) { bw = hist[i]; second = i; }
  }
  const hue2 = (second >= 0 && bw > total * .05)
    ? ((hx[second] / hist[second] + 360) % 360) : (hue + 42) % 360;
  return { hue, sat, hue2, lum: lum / n };
}

function applyPalette(p) {
  const s = document.documentElement.style;
  const h = p.hue.toFixed(1), h2 = p.hue2.toFixed(1), sa = p.sat.toFixed(0) + "%";
  s.setProperty("--h", h); s.setProperty("--h2", h2); s.setProperty("--sat", sa);
  s.setProperty("--s0", `hsl(${h} 17% 6.5%)`);
  s.setProperty("--s1", `hsl(${h} 15% 10.5%)`);
  s.setProperty("--s2", `hsl(${h} 13% 14.5%)`);
  s.setProperty("--s3", `hsl(${h} 11% 19%)`);
  s.setProperty("--s-in", `hsl(${h} 20% 5.5%)`);
  // dark lock: the shell dims + de-saturates brighter wallpapers just enough
  s.setProperty("--scrimA", clamp(.40 + .78 * p.lum, .44, .84).toFixed(3));
  const img = $("#wall");
  img.style.filter = `blur(${p.lum > .28 ? 8 : 2}px) brightness(${(1 - .18 * p.lum).toFixed(2)}) saturate(${(1 - .22 * p.lum).toFixed(2)})`;
}

const wallImg = $("#wall");
wallImg.src = `assets/wall-${wall}.jpg`;
(function () {
  const go = () => { try { applyPalette(derivePalette(wallImg)); } catch (e) {} };
  if (wallImg.complete && wallImg.naturalWidth) go();
  wallImg.addEventListener("load", go);
})();

/* ── 3. shared SVG defs: brass + dial gradients ───────────────────────── */
function brassDefs(svg) {
  const d = el("defs", {}, svg);
  const g = el("linearGradient", { id: "brass" + Math.random().toString(36).slice(2, 6), x1: "0", y1: "0", x2: ".7", y2: "1" }, d);
  return { d, g };
}

/* gear outline as a polygon path */
function gearPath(cx, cy, rOut, rRoot, teeth, tw = .46) {
  const pitch = 360 / teeth; let p = "";
  for (let i = 0; i < teeth; i++) {
    const a = i * pitch;
    const pts = [
      polar(cx, cy, rRoot, a - pitch * .5 * (1 - tw)),
      polar(cx, cy, rOut, a - pitch * .30 * tw),
      polar(cx, cy, rOut, a + pitch * .30 * tw),
      polar(cx, cy, rRoot, a + pitch * .5 * (1 - tw)),
    ];
    pts.forEach((q, j) => { p += (i === 0 && j === 0 ? "M" : "L") + q[0].toFixed(2) + "," + q[1].toFixed(2); });
  }
  return p + "Z";
}

/* ── 4. the great clock ───────────────────────────────────────────────── */
function buildClock() {
  const svg = $("#clock"), C = 340, R = 300;
  const defs = el("defs", {}, svg);
  const lg = (id, stops, x2 = ".6", y2 = "1") => {
    const g = el("linearGradient", { id, x1: "0", y1: "0", x2, y2 }, defs);
    stops.forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, g));
  };
  const rg = (id, stops) => {
    const g = el("radialGradient", { id, cx: ".38", cy: ".32", r: ".8" }, defs);
    stops.forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, g));
  };
  lg("case", [[0, "#f6e5bd"], [.28, "#cfae73"], [.55, "#8a6a37"], [.78, "#5d4520"], [1, "#d8bd8b"]]);
  lg("caseIn", [[0, "#6b5127"], [.5, "#a8874f"], [1, "#e2cb9b"]], ".4", "1");
  lg("hand", [[0, "#f7e9c6"], [.45, "#c9a768"], [1, "#6f5327"]]);
  lg("moon", [[0, "#fdf6e2"], [1, "#c9b98f"]]);
  const stc = c => ({ style: `stop-color:${c}` });
  const dial = el("radialGradient", { id: "dial", cx: ".38", cy: ".32", r: ".85" }, defs);
  [[0, "hsl(var(--h) 14% 17%)"], [.55, "hsl(var(--h) 16% 11%)"], [1, "hsl(var(--h) 20% 6%)"]]
    .forEach(([o, c]) => el("stop", Object.assign({ offset: o }, stc(c)), dial));
  const dial2 = el("radialGradient", { id: "dial2", cx: ".4", cy: ".34", r: ".9" }, defs);
  [[0, "hsl(var(--h) 18% 14%)"], [1, "hsl(var(--h) 20% 7%)"]]
    .forEach(([o, c]) => el("stop", Object.assign({ offset: o }, stc(c)), dial2));
  const sheen = el("radialGradient", { id: "sheen", cx: ".3", cy: ".22", r: ".75" }, defs);
  el("stop", { offset: "0", "stop-color": "#fff", "stop-opacity": ".13" }, sheen);
  el("stop", { offset: ".6", "stop-color": "#fff", "stop-opacity": "0" }, sheen);

  const ACC = "var(--acc)", BRASS = "#d9bb85";
  const accS = { style: "stroke:var(--acc)" }, accF = { style: "fill:var(--acc)" };

  /* case + bezel */
  el("circle", { cx: C, cy: C, r: R + 6, fill: "#1a1409", opacity: ".55" }, svg);
  el("circle", { cx: C, cy: C, r: R, fill: "url(#case)" }, svg);
  el("circle", { cx: C, cy: C, r: R - 4, fill: "none", stroke: "url(#caseIn)", "stroke-width": "7", opacity: ".85" }, svg);
  el("circle", { cx: C, cy: C, r: R - 30, fill: "none", stroke: "#241a0b", "stroke-width": "2", opacity: ".5" }, svg);
  for (let i = 0; i < 12; i++) {                                   // rivets
    const [x, y] = polar(C, C, R - 17, i * 30 + 15);
    el("circle", { cx: x, cy: y, r: 5.4, fill: "url(#case)", stroke: "#2c2010", "stroke-width": "1" }, svg);
    el("circle", { cx: x - 1.4, cy: y - 1.6, r: 1.8, fill: "#fff6dd", opacity: ".7" }, svg);
  }

  /* dial */
  el("circle", { cx: C, cy: C, r: R - 34, fill: "url(#dial)" }, svg);
  el("circle", { cx: C, cy: C, r: R - 34, fill: "url(#sheen)" }, svg);
  el("circle", { cx: C, cy: C, r: R - 34, fill: "none", stroke: "#000", "stroke-width": "8", opacity: ".35" }, svg);
  for (let r = 60; r < 236; r += 11)                                // guilloché
    el("circle", Object.assign({ cx: C, cy: C, r, fill: "none", "stroke-width": ".6", opacity: ".05" }, accS), svg);

  /* chapter ring + ticks */
  el("circle", { cx: C, cy: C, r: 259, fill: "none", stroke: BRASS, "stroke-width": "1.1", opacity: ".45" }, svg);
  el("circle", { cx: C, cy: C, r: 241, fill: "none", stroke: BRASS, "stroke-width": "1.1", opacity: ".3" }, svg);
  for (let i = 0; i < 60; i++) {
    const maj = i % 5 === 0;
    const [x1, y1] = polar(C, C, 257, i * 6), [x2, y2] = polar(C, C, maj ? 242 : 250, i * 6);
    el("line", { x1, y1, x2, y2, stroke: maj ? BRASS : "#cbbda4", "stroke-width": maj ? 2.6 : 1, opacity: maj ? .9 : .42 }, svg);
  }
  const skip = [0, 3, 6, 9];                                        // complications occupy 12/3/6/9
  for (let i = 0; i < 12; i++) {
    if (skip.includes(i)) continue;
    const [x, y] = polar(C, C, 221, i * 30);
    const t = el("text", { x, y: y + 11, "text-anchor": "middle", fill: "#efe3cb",
      "font-family": "Cinzel, serif", "font-size": i % 3 === 0 ? 30 : 26,
      "letter-spacing": "1", opacity: ".92" }, svg);
    t.textContent = ROMAN[i];
  }

  /* ── complications ── */
  const sub = (x, y, r) => {                                        // recessed sub-dial
    el("circle", { cx: x, cy: y, r, fill: "url(#dial2)" }, svg);
    el("circle", { cx: x, cy: y, r, fill: "none", stroke: "#000", "stroke-width": "5", opacity: ".35" }, svg);
    el("circle", { cx: x, cy: y, r: r + 2.5, fill: "none", stroke: BRASS, "stroke-width": "1.4", opacity: ".55" }, svg);
  };
  const label = (x, y, txt, size = 8.5, col = "rgba(239,227,203,.5)") => {
    const t = el("text", { x, y, "text-anchor": "middle", fill: col, "font-family": "Cinzel, serif",
      "font-size": size, "letter-spacing": "2.6" }, svg);
    t.textContent = txt;
  };

  /* moon phase (12) */
  const mY = C - 150;
  el("circle", { cx: C, cy: mY, r: 40 }, el("clipPath", { id: "moonclip" }, svg));
  sub(C, mY, 46);
  const sky = el("g", { "clip-path": "url(#moonclip)" }, svg);
  el("circle", { cx: C, cy: mY, r: 46, fill: "#0c0f1a" }, sky);
  [[-26, -20], [18, -26], [30, 8], [-14, 26], [6, 30], [-32, 6], [24, -4]].forEach(([dx, dy], i) =>
    el("circle", { cx: C + dx, cy: mY + dy, r: i % 3 ? .9 : 1.5, fill: "#e9e2c9", opacity: ".7" }, sky));
  el("circle", { cx: C + 6, cy: mY - 2, r: 26, fill: "url(#moon)" }, sky);
  el("circle", { cx: C - 8, cy: mY - 6, r: 26, fill: "#0c0f1a", opacity: ".93" }, sky);
  el("circle", { cx: C + 12, cy: mY + 6, r: 3.4, fill: "#b9ac8a", opacity: ".5" }, sky);
  label(C, mY + 62, "LUNA · XIX");

  /* date (3) */
  const dX = C + 150;
  el("rect", { x: dX - 34, y: C - 21, width: 68, height: 42, rx: 8, fill: "#0b0a09" }, svg);
  el("rect", { x: dX - 34, y: C - 21, width: 68, height: 42, rx: 8, fill: "none", stroke: BRASS, "stroke-width": "1.4", opacity: ".6" }, svg);
  el("rect", { x: dX - 34, y: C - 21, width: 68, height: 42, rx: 8, fill: "none", stroke: "#000", "stroke-width": "4", opacity: ".3" }, svg);
  const dd = el("text", { x: dX, y: C + 10, "text-anchor": "middle", fill: "#f1e7d2",
    "font-family": "Cinzel, serif", "font-size": 27 }, svg);
  dd.textContent = String(now.getDate()).padStart(2, "0");
  label(dX, C + 40, "DIES");

  /* power reserve (9) */
  const pX = C - 150, pY = C, pr = 46, A0 = -122, A1 = 122;
  const arc = (r, a0, a1) => { const [x0, y0] = polar(pX, pY, r, a0), [x1, y1] = polar(pX, pY, r, a1);
    return `M${x0.toFixed(1)},${y0.toFixed(1)} A${r},${r} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1.toFixed(1)},${y1.toFixed(1)}`; };
  el("path", { d: arc(pr, A0, A1), fill: "none", stroke: "#0a0908", "stroke-width": "13", "stroke-linecap": "round" }, svg);
  el("path", { d: arc(pr, A0, A1), fill: "none", stroke: BRASS, "stroke-width": "1", opacity: ".35" }, svg);
  const val = 78, vA = A0 + (A1 - A0) * val / 100;
  el("path", Object.assign({ d: arc(pr, A0, vA), fill: "none", "stroke-width": "6", "stroke-linecap": "round", opacity: ".92" }, accS), svg);
  for (let i = 0; i <= 4; i++) {
    const a = A0 + (A1 - A0) * i / 4;
    const [x1, y1] = polar(pX, pY, pr - 12, a), [x2, y2] = polar(pX, pY, pr - 6, a);
    el("line", { x1, y1, x2, y2, stroke: "#e7dcc4", "stroke-width": "1.4", opacity: ".55" }, svg);
  }
  const [nx, ny] = polar(pX, pY, pr - 9, vA);
  el("line", { x1: pX, y1: pY, x2: nx, y2: ny, stroke: "#f0e0bb", "stroke-width": "2.4", "stroke-linecap": "round" }, svg);
  el("circle", { cx: pX, cy: pY, r: 4.4, fill: BRASS }, svg);
  label(pX, pY + 34, "RESERVE · 78", 8);

  /* small seconds (6) */
  const sY = C + 150;
  sub(C, sY, 50);
  for (let i = 0; i < 12; i++) {
    const [x1, y1] = polar(C, sY, 44, i * 30), [x2, y2] = polar(C, sY, i % 3 ? 39 : 35, i * 30);
    el("line", { x1, y1, x2, y2, stroke: i % 3 ? "#cbbda4" : BRASS, "stroke-width": i % 3 ? 1 : 2, opacity: ".6" }, svg);
  }
  label(C, sY + 24, "SECVM", 7.5);
  const [sx2, sy2] = polar(C, sY, 40, SEC * 6);
  el("line", Object.assign({ x1: C, y1: sY + 8, x2: sx2, y2: sy2, "stroke-width": "1.8", "stroke-linecap": "round" }, accS), svg);
  el("circle", { cx: C, cy: sY, r: 3, fill: BRASS }, svg);

  /* signature */
  const sig = el("text", { x: C, y: C + 72, "text-anchor": "middle", fill: "rgba(217,187,133,.75)",
    "font-family": "Cinzel, serif", "font-size": 12.5, "letter-spacing": "5" }, svg);
  sig.textContent = "HOROLOGIVM";

  /* hands */
  const spade = (len, w) => `M0,${-len} L${w},${-len * .62} L${w * .55},${-len * .3}
    L${w * 1.5},${-len * .18} L${w * .5},0 L0,${len * .16} L${-w * .5},0 L${-w * 1.5},${-len * .18}
    L${-w * .55},${-len * .3} L${-w},${-len * .62} Z`;
  const hands = el("g", { id: "handg" }, svg);
  const mk = (d, ang, extra = {}) => el("path", Object.assign({ d, fill: "url(#hand)",
    stroke: "#241a0b", "stroke-width": "1.2", "stroke-linejoin": "round",
    transform: `rotate(${ang} ${C} ${C})` }, extra), hands);
  mk(spade(150, 9), (H % 12) * 30 + M * .5);
  mk(spade(212, 6.6), M * 6 + SEC * .1);
  const sec = el("g", { transform: `rotate(${SEC * 6} ${C} ${C})` }, hands);
  el("line", Object.assign({ x1: C, y1: C + 44, x2: C, y2: C - 236, "stroke-width": "2", "stroke-linecap": "round" }, accS), sec);
  el("circle", Object.assign({ cx: C, cy: C - 196, r: 5, fill: "none", "stroke-width": "2" }, accS), sec);
  el("circle", Object.assign({ cx: C, cy: C + 44, r: 7 }, accF), sec);
  el("circle", { cx: C, cy: C, r: 13, fill: "url(#case)", stroke: "#2c2010", "stroke-width": "1.2" }, svg);
  el("circle", { cx: C, cy: C, r: 4.5, fill: "#2c2010" }, svg);
  el("circle", { cx: C, cy: C, r: 1.6, fill: "#fff3d6" }, svg);
}

/* ── 5. arch, background movement, flanking gear train ───────────────── */
function buildArch() {
  const svg = $("#arch");
  const defs = el("defs", {}, svg);
  const g = el("linearGradient", { id: "ab", x1: "0", y1: "1", x2: ".4", y2: "0" }, defs);
  [[0, "#8a6a37"], [.45, "#d9bb85"], [1, "#f4e2b6"]].forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, g));
  const B = "url(#ab)";
  const arch = "M-150,44 C-150,-66 -46,-96 0,-186 C46,-96 150,-66 150,44";
  el("path", { d: arch, fill: "none", stroke: B, "stroke-width": "3.4", opacity: ".9", "stroke-linecap": "round" }, svg);
  el("path", { d: "M-132,44 C-132,-52 -40,-82 0,-164 C40,-82 132,-52 132,44",
    fill: "none", stroke: B, "stroke-width": "1.4", opacity: ".45" }, svg);
  [[0, -116], [-19, -92], [19, -92]].forEach(([x, y]) =>
    el("circle", { cx: x, cy: y, r: 13, fill: "none", stroke: B, "stroke-width": "1.4", opacity: ".6" }, svg));
  el("line", { x1: 0, y1: -78, x2: 0, y2: 30, stroke: B, "stroke-width": "1.2", opacity: ".35" }, svg);
  [-150, 150].forEach(x => {                                       // pinnacles
    el("path", { d: `M${x - 15},44 L${x},-6 L${x + 15},44 Z`, fill: "none", stroke: B, "stroke-width": "1.8", opacity: ".8" }, svg);
    el("circle", { cx: x, cy: -13, r: 4.4, fill: B, opacity: ".85" }, svg);
    el("circle", { cx: x, cy: 56, r: 4, fill: B, opacity: ".7" }, svg);
  });
  el("line", { x1: -186, y1: 44, x2: 186, y2: 44, stroke: B, "stroke-width": "2.2", opacity: ".7" }, svg);
  el("line", { x1: -168, y1: 52, x2: 168, y2: 52, stroke: B, "stroke-width": "1", opacity: ".3" }, svg);
}

function buildMovement() {
  const bg = $("#biggear");
  el("path", { d: gearPath(0, 0, 372, 340, 44, .5), fill: "none", stroke: "#d9bb85",
    "stroke-width": "2", opacity: ".10", transform: "rotate(-7)" }, bg);
  el("circle", { r: 322, fill: "none", stroke: "#d9bb85", "stroke-width": "1.4", opacity: ".08" }, bg);
  el("circle", { r: 250, fill: "none", stroke: "#d9bb85", "stroke-width": "1", opacity: ".05" }, bg);

  const gs = $("#gears"), defs = el("defs", {}, gs);
  const g = el("linearGradient", { id: "gb", x1: "0", y1: "0", x2: ".8", y2: "1" }, defs);
  [[0, "#f2dfb2"], [.4, "#c3a061"], [.72, "#7d5f2b"], [1, "#d9bb85"]].forEach(([o, c]) => el("stop", { offset: o, "stop-color": c }, g));
  const gear = (cx, cy, rO, rI, teeth, ang) => {
    const grp = el("g", { transform: `rotate(${ang} ${cx} ${cy})` }, gs);
    el("path", { d: gearPath(cx, cy, rO, rI, teeth, .48), fill: "url(#gb)", stroke: "#2b2010", "stroke-width": "1.1" }, grp);
    el("circle", { cx, cy, r: rI * .58, fill: "#100d08", opacity: ".9" }, grp);
    el("circle", { cx, cy, r: rI * .22, fill: "url(#gb)" }, grp);
    for (let i = 0; i < 5; i++) {                                   // spokes
      const [x, y] = polar(cx, cy, rI * .40, i * 72 + 18);
      el("circle", { cx: x, cy: y, r: rI * .12, fill: "#0e0b07", opacity: ".8" }, grp);
    }
    el("circle", { cx, cy, r: rI * .1, fill: "#e8d3a4", opacity: ".8" }, grp);
  };
  gear(96, 128, 74, 60, 22, 8);
  gear(196, 78, 50, 40, 15, 24);
  gear(178, 168, 34, 27, 11, 3);
}

/* ── 6. rail, top bar, gauges, calendar ───────────────────────────────── */
function buildRail() {
  const ws = $("#ws");
  for (let i = 1; i <= 9; i++) {
    const d = document.createElement("div");
    d.className = "ws" + (i === 1 ? " on" : "");
    d.innerHTML = ROMAN[i - 1] + (i === 2 || i === 5 ? '<i class="dotp"></i>' : "");
    ws.appendChild(d);
  }
}

const WD = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];
const MO = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];

function buildTopBar() {
  $("#tbdate").textContent = `${WD[now.getDay()]} · ${now.getDate()} ${MO[now.getMonth()]}`;
}

const GAUGES = [
  { t: "CPU", v: 23, max: 100, unit: "%", sub: "8 cores" },
  { t: "MEM", v: 61, max: 100, unit: "%", sub: "9.8 / 16 G" },
  { t: "TEMP", v: 47, max: 95, unit: "°", sub: "fan 1200" },
];
function buildGauges() {
  const host = $("#gauges");
  GAUGES.forEach((g, i) => {
    const wrap = document.createElement("div"); wrap.className = "gauge";
    const svg = el("svg", { viewBox: "0 0 118 82" });
    const cx = 59, cy = 60, r = 40, A0 = -125, A1 = 125;
    const arc = (rr, a0, a1) => { const [x0, y0] = polar(cx, cy, rr, a0), [x1, y1] = polar(cx, cy, rr, a1);
      return `M${x0.toFixed(1)},${y0.toFixed(1)} A${rr},${rr} 0 ${a1 - a0 > 180 ? 1 : 0} 1 ${x1.toFixed(1)},${y1.toFixed(1)}`; };
    el("path", { d: arc(r, A0, A1), fill: "none", stroke: "#0a0908", "stroke-width": "12", "stroke-linecap": "round" }, svg);
    el("path", { d: arc(r, A0, A1), fill: "none", stroke: "rgba(217,187,133,.35)", "stroke-width": "1" }, svg);
    const frac = g.v / g.max, vA = A0 + (A1 - A0) * frac;
    el("path", { d: arc(r, A0, vA), fill: "none", "stroke-width": "6", "stroke-linecap": "round", opacity: ".95",
      style: `stroke:var(${i === 2 ? "--acc2" : "--acc"})` }, svg);
    for (let k = 0; k <= 4; k++) {
      const a = A0 + (A1 - A0) * k / 4;
      const [x1, y1] = polar(cx, cy, r - 11, a), [x2, y2] = polar(cx, cy, r - 6, a);
      el("line", { x1, y1, x2, y2, stroke: "#e7dcc4", "stroke-width": "1.2", opacity: ".45" }, svg);
    }
    const [nx, ny] = polar(cx, cy, r - 8, vA);
    el("line", { x1: cx, y1: cy, x2: nx, y2: ny, stroke: "#f0e0bb", "stroke-width": "2", "stroke-linecap": "round" }, svg);
    el("circle", { cx, cy, r: 4, fill: "#d9bb85" }, svg);
    const t = el("text", { x: cx, y: cy - 8, "text-anchor": "middle", fill: "#f3ece1",
      "font-family": "JetBrains Mono NF, monospace", "font-size": "15" }, svg);
    t.textContent = g.v + g.unit;
    const s = el("text", { x: cx, y: cy + 12, "text-anchor": "middle", fill: "rgba(243,236,225,.4)",
      "font-family": "Cinzel, serif", "font-size": "7.5", "letter-spacing": "1.6" }, svg);
    s.textContent = g.sub;
    wrap.appendChild(svg);
    const l = document.createElement("div"); l.className = "glabel"; l.textContent = g.t;
    wrap.appendChild(l);
    host.appendChild(wrap);
  });
}

function buildCalendar() {
  const y = now.getFullYear(), m = now.getMonth(), today = now.getDate();
  $("#caltitle").textContent = `${MO[m]} · ${y}`;
  const cal = $("#cal");
  ["S", "M", "T", "W", "T", "F", "S"].forEach(w => {
    const d = document.createElement("div"); d.className = "cw"; d.textContent = w; cal.appendChild(d);
  });
  const first = new Date(y, m, 1).getDay(), days = new Date(y, m + 1, 0).getDate(),
    prev = new Date(y, m, 0).getDate();
  const evts = new Set([6, 12, today, 21, 27]);
  for (let i = 0; i < 42; i++) {
    const n = i - first + 1;
    const d = document.createElement("div");
    let txt, cls = "cd";
    if (n < 1) { txt = prev + n; cls += " dim"; }
    else if (n > days) { txt = n - days; cls += " dim"; }
    else { txt = n; if (n === today) cls += " today"; if (evts.has(n)) cls += " evt"; }
    d.className = cls; d.textContent = txt; cal.appendChild(d);
  }
}

function buildArt() {
  const svg = $("#artgear");
  el("path", { d: gearPath(50, 50, 46, 39, 20, .46), fill: "none", stroke: "#f0dcac",
    "stroke-width": "1.6", opacity: ".8", transform: "rotate(6 50 50)" }, svg);
  el("circle", { cx: 50, cy: 50, r: 26, fill: "none", stroke: "#f0dcac", "stroke-width": "1", opacity: ".5" }, svg);
}

/* ── 7. go ────────────────────────────────────────────────────────────── */
buildClock(); buildArch(); buildMovement(); buildRail(); buildTopBar();
buildGauges(); buildCalendar(); buildArt();

if (!frozen) {
  const hands = document.getElementById("handg");
  const tick = () => {
    const n = new Date(), hh = n.getHours(), mm = n.getMinutes(), ss = n.getSeconds();
    hands.children[0].setAttribute("transform", `rotate(${(hh % 12) * 30 + mm * .5} 340 340)`);
    hands.children[1].setAttribute("transform", `rotate(${mm * 6 + ss * .1} 340 340)`);
    hands.children[2].setAttribute("transform", `rotate(${ss * 6} 340 340)`);
  };
  tick(); setInterval(tick, 1000);
}