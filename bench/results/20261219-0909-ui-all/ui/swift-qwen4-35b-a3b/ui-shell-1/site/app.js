/* ═══════════════════════════════════════════════════════════════
   HOROLOGIVM — runtime wallpaper palette, horology, machinery
   ═══════════════════════════════════════════════════════════════ */
"use strict";
const $ = s => document.querySelector(s);
const SVGNS = "http://www.w3.org/2000/svg";

/* ── URL parameters ─────────────────────────────────────────── */
const q = new URLSearchParams(location.search);
const WALL = Math.min(3, Math.max(1, parseInt(q.get("wall"), 10) || 1));
let frozen = null;
const tParam = q.get("time");
if (tParam && /^\d{1,2}:\d{2}$/.test(tParam)) frozen = tParam.split(":").map(Number);

const now = new Date();
if (frozen) now.setHours(frozen[0], frozen[1], 13, 0);

/* ── wallpaper ──────────────────────────────────────────────── */
const wallImg = $("#wall");
wallImg.src = `assets/wall-${WALL}.jpg`;

/* ── helpers ────────────────────────────────────────────────── */
function rgb2hsl(r, g, b) {
  r /= 255; g /= 255; b /= 255;
  const mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
  let h = 0, s = 0;
  if (d) {
    s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
    if (mx === r) h = (g - b) / d + (g < b ? 6 : 0);
    else if (mx === g) h = (b - r) / d + 2;
    else h = (r - g) / d + 4;
    h *= 60;
  }
  return [h, s, l];
}
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
function toRoman(n) {
  const map = [[1000,"M"],[900,"CM"],[500,"D"],[400,"CD"],[100,"C"],[90,"XC"],[50,"L"],[40,"XL"],[10,"X"],[9,"IX"],[5,"V"],[4,"IV"],[1,"I"]];
  let out = ""; for (const [v, s] of map) while (n >= v) { out += s; n -= v; } return out;
}

/* ── wallpaper-reactive palette ─────────────────────────────── */
function extractPalette(img) {
  try {
    const c = document.createElement("canvas");
    c.width = 96; c.height = 54;
    const x = c.getContext("2d", { willReadFrequently: true });
    x.drawImage(img, 0, 0, 96, 54);
    const d = x.getImageData(0, 0, 96, 54).data;
    const N = 36, bins = [];
    for (let i = 0; i < N; i++) bins.push({ w: 0, r: 0, g: 0, b: 0 });
    let tintX = 0, tintY = 0, tintW = 0;
    for (let i = 0; i < d.length; i += 4) {
      const r = d[i], g = d[i + 1], b = d[i + 2];
      const [h, s, l] = rgb2hsl(r, g, b);
      if (s > 0.06) {
        const a = h * Math.PI / 180;
        tintX += Math.cos(a) * s; tintY += Math.sin(a) * s; tintW += s;
      }
      if (s < 0.20 || l < 0.14 || l > 0.88) continue;
      const k = Math.floor(h / 360 * N) % N;
      const w = s * (1 - Math.abs(l - 0.55) * 1.3);
      bins[k].w += w; bins[k].r += r * w; bins[k].g += g * w; bins[k].b += b * w;
    }
    const cand = bins.map((b, i) => ({ i, ...b }))
      .filter(b => b.w > 0)
      .sort((a, b) => b.w - a.w);
    const pick = [];
    for (const b of cand) {
      const h = b.i * 10 + 5;
      if (pick.every(p => {
        const dh = Math.abs(p.h - h); return Math.min(dh, 360 - dh) > 26;
      })) pick.push({ ...b, h });
      if (pick.length === 2) break;
    }
    if (!pick.length) return null;
    const mk = (p) => {
      const [h, s, l] = rgb2hsl(p.r / p.w, p.g / p.w, p.b / p.w);
      return { h, s: clamp(s * 0.95 + 0.12, 0.38, 0.82), l: clamp(l + 0.06, 0.58, 0.72) };
    };
    const a1 = mk(pick[0]);
    let a2;
    if (pick[1]) a2 = mk(pick[1]);
    else a2 = { h: (a1.h + 150) % 360, s: 0.45, l: 0.66 };
    const tintH = tintW > 0 ? ((Math.atan2(tintY, tintX) * 180 / Math.PI) + 360) % 360 : 250;
    return { a1, a2, tintH: Math.round(tintH) };
  } catch (e) { return null; }
}

function applyPalette(p) {
  const root = document.documentElement.style;
  const hsl = (c, a) => a === undefined
    ? `hsl(${c.h.toFixed(1)} ${(c.s * 100).toFixed(1)}% ${(c.l * 100).toFixed(1)}%)`
    : `hsla(${c.h.toFixed(1)}, ${(c.s * 100).toFixed(1)}%, ${(c.l * 100).toFixed(1)}%, ${a})`;
  root.setProperty("--tintH", p.tintH);
  root.setProperty("--acc1", hsl(p.a1));
  root.setProperty("--acc1-soft", hsl(p.a1, 0.20));
  root.setProperty("--acc1-line", hsl(p.a1, 0.5));
  root.setProperty("--acc2", hsl(p.a2));
  root.setProperty("--acc2-soft", hsl(p.a2, 0.20));
}

wallImg.addEventListener("load", () => {
  const p = extractPalette(wallImg);
  if (p) applyPalette(p);
});
if (wallImg.complete && wallImg.naturalWidth) {
  const p = extractPalette(wallImg);
  if (p) applyPalette(p);
}

/* ── gear builder ───────────────────────────────────────────── */
function gearSVG(teeth, rTip, rRoot, fill, opacity, rot) {
  const step = Math.PI * 2 / teeth;
  let d = "";
  for (let i = 0; i < teeth; i++) {
    const a = i * step + rot * Math.PI / 180;
    const p = (r, off) => `${(r * Math.cos(a + off * step)).toFixed(2)} ${(r * Math.sin(a + off * step)).toFixed(2)}`;
    d += (i ? "L" : "M") + p(rRoot, 0) + "L" + p(rRoot, 0.28) + "L" + p(rTip, 0.38) +
         "L" + p(rTip, 0.62) + "L" + p(rRoot, 0.72) + "L" + p(rRoot, 1);
  }
  d += "Z";
  const hole = rRoot * 0.42;
  return `<path d="${d} M ${hole} 0 A ${hole} ${hole} 0 1 0 ${-hole} 0 A ${hole} ${hole} 0 1 0 ${hole} 0 Z"
    fill="${fill}" fill-rule="evenodd" opacity="${opacity}"/>`;
}

function mountGear(el, teeth, rTip, rRoot, color, opacity, rot) {
  el.setAttribute("viewBox", `${-rTip - 2} ${-rTip - 2} ${2 * rTip + 4} ${2 * rTip + 4}`);
  el.innerHTML = gearSVG(teeth, rTip, rRoot, color, opacity, rot);
}
mountGear($("#headGear"), 10, 11, 8.4, "#c9a55c", 0.9, 8);
mountGear($("#artGear"), 12, 11, 8.2, "#17131c", 0.55, 15);

/* ── clock ──────────────────────────────────────────────────── */
const C = 260;
const NUM = ["XII","I","II","III","IIII","V","VI","VII","VIII","IX","X","XI"];
function polar(r, deg) { const a = deg * Math.PI / 180; return [C + r * Math.sin(a), C - r * Math.cos(a)]; }

function buildDial() {
  let s = "";
  // minute track
  for (let i = 0; i < 60; i++) {
    const deg = i * 6, major = i % 5 === 0;
    const [x1, y1] = polar(major ? 224 : 232, deg);
    const [x2, y2] = polar(242, deg);
    s += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"
      stroke="${major ? "#c9a55c" : "#6f6350"}" stroke-width="${major ? 2.4 : 1}" opacity="${major ? 0.85 : 0.55}"/>`;
  }
  // numerals
  for (let i = 0; i < 12; i++) {
    const [x, y] = polar(194, i * 30);
    s += `<text x="${x.toFixed(1)}" y="${y.toFixed(1)}" text-anchor="middle" dominant-baseline="central"
      font-family="Cinzel" font-weight="${i % 3 === 0 ? 700 : 600}" font-size="${i % 3 === 0 ? 40 : 34}"
      fill="${i % 3 === 0 ? "#e9e0cd" : "#c9bda4"}" opacity="${i % 3 === 0 ? 0.98 : 0.85}">${NUM[i]}</text>`;
  }
  // brand
  s += `<text x="${C}" y="326" text-anchor="middle" font-family="Cinzel" font-size="17" letter-spacing="6"
    fill="#9a8a6a" font-weight="600">HOROLOGIVM</text>`;

  /* — complication: power reserve at 12 — */
  {
    const cx = C, cy = C - 128, r = 38;
    const pt = (deg) => [cx + r * Math.cos(deg * Math.PI / 180), cy - r * Math.sin(deg * Math.PI / 180)];
    const [ax, ay] = pt(150), [bx, by] = pt(30);
    s += `<circle cx="${cx}" cy="${cy}" r="${r + 8}" fill="#17151d" stroke="rgba(201,165,92,.4)" stroke-width="1.4"/>`;
    s += `<path d="M ${ax} ${ay} A ${r} ${r} 0 1 1 ${bx} ${by}" fill="none" stroke="#4a4234" stroke-width="3" stroke-linecap="round"/>`;
    const frac = 0.78, ndeg = 150 - 120 * frac;
    s += `<path d="M ${ax} ${ay} A ${r} ${r} 0 1 1 ${pt(ndeg)[0]} ${pt(ndeg)[1]}" fill="none" stroke="#c9a55c" stroke-width="3" stroke-linecap="round" opacity=".9"/>`;
    for (let i = 0; i <= 4; i++) {
      const td = 150 - 30 * i;
      const [x1, y1] = [cx + (r - 7) * Math.cos(td * Math.PI / 180), cy - (r - 7) * Math.sin(td * Math.PI / 180)];
      const [x2, y2] = [cx + (r - 2) * Math.cos(td * Math.PI / 180), cy - (r - 2) * Math.sin(td * Math.PI / 180)];
      s += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#8a7a5c" stroke-width="1.4"/>`;
    }
    const [nx, ny] = [cx + (r - 10) * Math.cos(ndeg * Math.PI / 180), cy - (r - 10) * Math.sin(ndeg * Math.PI / 180)];
    s += `<line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="#ecd9a8" stroke-width="2.4" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="3.4" fill="#c9a55c" stroke="#241c10" stroke-width="1"/>
      <text x="${cx}" y="${cy + 21}" text-anchor="middle" font-family="Cinzel" font-size="10" letter-spacing="2" fill="#9a8a6a">RES</text>`;
  }
  /* — complication: date aperture at 3 — */
  {
    const cx = C + 128, cy = C;
    s += `<rect x="${cx - 31}" y="${cy - 20}" width="62" height="40" rx="9" fill="#131118"
      stroke="rgba(201,165,92,.45)" stroke-width="1.4"/>
      <rect x="${cx - 27}" y="${cy - 16}" width="54" height="32" rx="6" fill="none" stroke="rgba(0,0,0,.6)" stroke-width="1"/>
      <text id="dateTxt" x="${cx}" y="${cy + 1}" text-anchor="middle" dominant-baseline="central"
      font-family="Cinzel" font-weight="700" font-size="25" fill="#e9e0cd">--</text>`;
  }
  /* — complication: small seconds at 6 — */
  {
    const cx = C, cy = C + 128, r = 42;
    s += `<circle cx="${cx}" cy="${cy}" r="${r + 6}" fill="#17151d" stroke="rgba(201,165,92,.4)" stroke-width="1.4"/>`;
    for (let i = 0; i < 12; i++) {
      const deg = i * 30, major = i % 3 === 0;
      const [x1, y1] = [cx + (major ? 30 : 34) * Math.sin(deg * Math.PI / 180), cy - (major ? 30 : 34) * Math.cos(deg * Math.PI / 180)];
      const [x2, y2] = [cx + 38 * Math.sin(deg * Math.PI / 180), cy - 38 * Math.cos(deg * Math.PI / 180)];
      s += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}"
        stroke="${major ? "#c9a55c" : "#6f6350"}" stroke-width="${major ? 2 : 1}" opacity=".8"/>`;
    }
    s += `<g id="secG"><line x1="${cx}" y1="${cy + 12}" x2="${cx}" y2="${cy - 30}" style="stroke:var(--acc1)" stroke-width="2" stroke-linecap="round"/></g>
      <circle cx="${cx}" cy="${cy}" r="3.2" fill="#c9a55c" stroke="#241c10" stroke-width="1"/>`;
  }
  /* — complication: moon phase at 9 — */
  {
    const cx = C - 128, cy = C, r = 44;
    s += `<defs>
      <clipPath id="moonClip"><circle cx="${cx}" cy="${cy}" r="${r}"/></clipPath>
      <radialGradient id="skyG" cx="50%" cy="42%"><stop offset="0%" stop-color="#1b2133"/><stop offset="100%" stop-color="#0b0d16"/></radialGradient>
      <radialGradient id="moonG" cx="42%" cy="38%"><stop offset="0%" stop-color="#efe9d8"/><stop offset="100%" stop-color="#b3ac99"/></radialGradient>
    </defs>
    <circle cx="${cx}" cy="${cy}" r="${r + 6}" fill="#17151d" stroke="rgba(201,165,92,.4)" stroke-width="1.4"/>
    <g clip-path="url(#moonClip)">
      <circle cx="${cx}" cy="${cy}" r="${r}" fill="url(#skyG)"/>
      <circle cx="${cx - 26}" cy="${cy - 20}" r="1.3" fill="#cfd6e4" opacity=".9"/>
      <circle cx="${cx + 30}" cy="${cy - 26}" r="1" fill="#cfd6e4" opacity=".7"/>
      <circle cx="${cx + 24}" cy="${cy + 28}" r="1.2" fill="#cfd6e4" opacity=".8"/>
      <circle cx="${cx - 30}" cy="${cy + 22}" r="0.9" fill="#cfd6e4" opacity=".6"/>
      <circle cx="${cx + 6}" cy="${cy - 33}" r="0.8" fill="#cfd6e4" opacity=".5"/>
      <circle cx="${cx + 5}" cy="${cy}" r="24" fill="url(#moonG)"/>
      <circle cx="${cx - 2}" cy="${cy - 7}" r="4.4" fill="rgba(0,0,0,.14)"/>
      <circle cx="${cx + 12}" cy="${cy + 8}" r="3.2" fill="rgba(0,0,0,.12)"/>
      <circle cx="${cx + 2}" cy="${cy + 14}" r="2.2" fill="rgba(0,0,0,.10)"/>
      <circle cx="${cx - 9}" cy="${cy}" r="24" fill="#0d1019" opacity=".97"/>
    </g>`;
  }
  /* — hands — */
  s += `<defs>
    <linearGradient id="brassH" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0" stop-color="#f0dcae"/><stop offset=".55" stop-color="#c9a55c"/><stop offset="1" stop-color="#7a5f2e"/>
    </linearGradient>
  </defs>
  <g id="hourG"><path d="M -8 18 L -4.6 -58 L -2.2 -106 L 0 -122 L 2.2 -106 L 4.6 -58 L 8 18 Z"
    fill="url(#brassH)" stroke="#241c10" stroke-width="1.2"/></g>
  <g id="minG"><path d="M -5.6 20 L -3.2 -88 L -1.6 -158 L 0 -176 L 1.6 -158 L 3.2 -88 L 5.6 20 Z"
    fill="url(#brassH)" stroke="#241c10" stroke-width="1.1"/></g>
  <g id="hrG"><circle cx="${C}" cy="${C}" r="10.5" fill="url(#brassH)" stroke="#241c10" stroke-width="1.4"/>
    <circle id="jewel" cx="${C}" cy="${C}" r="4.6" style="fill:var(--acc1)" stroke="rgba(0,0,0,.45)" stroke-width="1"/></g>`;
  $("#dialSvg").innerHTML = s;
}
buildDial();

/* ring rivets */
{
  const clock = $("#clock");
  for (let i = 0; i < 12; i++) {
    const a = i * 30 * Math.PI / 180;
    const el = document.createElement("span");
    el.className = "rivet";
    el.style.left = `calc(50% + ${(232 * Math.sin(a)).toFixed(1)}px - 4.5px)`;
    el.style.top = `calc(50% - ${(232 * Math.cos(a)).toFixed(1)}px - 4.5px)`;
    clock.appendChild(el);
  }
}
/* panel rivets along the gothic arch + base corners */
{
  const panel = document.querySelector(".clock-panel");
  const pts = [];
  for (const deg of [28, 62, 90, 118, 152]) {
    const a = deg * Math.PI / 180;
    pts.push([320 + 292 * Math.cos(a), 300 - 278 * Math.sin(a)]);
  }
  pts.push([22, 758], [618, 758]);
  for (const [x, y] of pts) {
    const el = document.createElement("span");
    el.className = "rivet";
    el.style.left = `${x - 4.5}px`; el.style.top = `${y - 4.5}px`;
    panel.appendChild(el);
  }
}

/* gears peeking behind the clock panel (clipped by their own layer) */
{
  const panel = document.querySelector(".clock-panel");
  const deco = document.createElement("div");
  deco.style.cssText = "position:absolute;inset:0;border-radius:inherit;overflow:hidden;pointer-events:none;z-index:0;";
  const g1 = document.createElementNS(SVGNS, "svg");
  g1.setAttribute("width", 300); g1.setAttribute("height", 300);
  g1.style.cssText = "position:absolute;left:-84px;bottom:-70px;opacity:.14;";
  mountGear(g1, 18, 140, 118, "#c9a55c", 1, 7);
  const g2 = document.createElementNS(SVGNS, "svg");
  g2.setAttribute("width", 210); g2.setAttribute("height", 210);
  g2.style.cssText = "position:absolute;right:-52px;top:150px;opacity:.11;";
  mountGear(g2, 14, 96, 80, "#c9a55c", 1, 14);
  deco.appendChild(g1); deco.appendChild(g2);
  panel.insertBefore(deco, panel.firstChild);
}

/* ── time ───────────────────────────────────────────────────── */
function setTime(d) {
  const h = d.getHours(), m = d.getMinutes(), s = d.getSeconds();
  const hA = (h % 12 + m / 60) * 30, mA = (m + s / 60) * 6, sA = s * 6;
  $("#hourG").setAttribute("transform", `rotate(${hA} ${C} ${C})`);
  $("#minG").setAttribute("transform", `rotate(${mA} ${C} ${C})`);
  $("#secG").setAttribute("transform", `rotate(${sA} ${C} ${C + 128})`);
  $("#roH").textContent = String(h).padStart(2, "0");
  $("#roM").textContent = String(m).padStart(2, "0");
}
setTime(now);
if (!frozen) setInterval(() => setTime(new Date()), 1000);

/* date complications */
{
  const d = now;
  $("#dateTxt").textContent = d.getDate();
  const MONTHS = ["Ian","Feb","Mar","Apr","Mai","Iun","Iul","Aug","Sep","Oct","Nov","Dec"];
  const DOW = ["SUN","MON","TUE","WED","THU","FRI","SAT"];
  $("#roDate").textContent = `${d.getDate()} · ${MONTHS[d.getMonth()].toUpperCase()} · ${toRoman(d.getFullYear())}`;
  $("#pillDate").textContent = `${DOW[d.getDay()]} · ${d.getDate()} ${MONTHS[d.getMonth()].toUpperCase()}`;
}

/* ── workspace indicators ───────────────────────────────────── */
{
  const ws = $("#ws");
  for (let i = 1; i <= 5; i++) {
    const el = document.createElement("span");
    el.className = "ws-i" + (i === 3 ? " on" : "");
    el.textContent = i;
    ws.appendChild(el);
  }
}

/* ── gauges ─────────────────────────────────────────────────── */
function buildGauge(host, { label, sub, value, max, unit }) {
  const w = 76, h = 52, cx = 38, cy = 46, r = 32;
  const pt = (frac) => {
    const a = Math.PI - frac * Math.PI;
    return [cx + r * Math.cos(a), cy - r * Math.sin(a)];
  };
  const [x0, y0] = pt(0), [x1, y1] = pt(1);
  const face = `M ${x0} ${y0} A ${r} ${r} 0 0 1 ${x1} ${y1} Z`;
  const frac = clamp(value / max, 0, 1);
  const [nx, ny] = pt(frac);
  let ticks = "";
  for (let i = 0; i <= 10; i++) {
    const a = Math.PI - (i / 10) * Math.PI;
    const r1 = i % 5 === 0 ? r - 8 : r - 5;
    ticks += `<line x1="${(cx + r1 * Math.cos(a)).toFixed(1)}" y1="${(cy - r1 * Math.sin(a)).toFixed(1)}"
      x2="${(cx + (r - 2) * Math.cos(a)).toFixed(1)}" y2="${(cy - (r - 2) * Math.sin(a)).toFixed(1)}"
      stroke="#8a7a5c" stroke-width="${i % 5 === 0 ? 1.6 : 1}" opacity=".7"/>`;
  }
  const el = document.createElement("div");
  el.className = "gauge clay-in";
  el.innerHTML = `
    <svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}">
      <path d="${face}" fill="hsl(var(--tintH) 12% 10%)" stroke="rgba(201,165,92,.5)" stroke-width="1.6"/>
      ${ticks}
      <path d="M ${x0} ${y0} A ${r} ${r} 0 0 1 ${x1} ${y1}" fill="none" style="stroke:var(--acc1)" stroke-width="3.4"
        stroke-linecap="round" pathLength="100" stroke-dasharray="${(frac * 100).toFixed(1)} 100" opacity=".9"/>
      <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="#ecd9a8" stroke-width="2.2" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="3.6" fill="#c9a55c" stroke="#241c10" stroke-width="1"/>
    </svg>
    <div class="g-t"><b>${value}${unit}</b><i>${label} · ${sub}</i></div>`;
  host.appendChild(el);
}
buildGauge($("#gauges"), { label: "CPU", sub: "octo-core", value: 43, max: 100, unit: "%" });
buildGauge($("#gauges"), { label: "RAM", sub: "of 32 GiB", value: 61, max: 100, unit: "%" });
buildGauge($("#gauges"), { label: "Temp", sub: "hearth", value: 52, max: 90, unit: "°" });

/* ── calendar ───────────────────────────────────────────────── */
{
  const d = now, y = d.getFullYear(), mo = d.getMonth();
  const MONTHS = ["January","February","March","April","May","June","July","August","September","October","November","December"];
  $("#calMonth").textContent = MONTHS[mo];
  $("#calYear").textContent = toRoman(y);
  const first = new Date(y, mo, 1).getDay();
  const days = new Date(y, mo + 1, 0).getDate();
  const prevDays = new Date(y, mo, 0).getDate();
  let g = "";
  for (const w of ["S","M","T","W","T","F","S"]) g += `<span class="cal-dow">${w}</span>`;
  for (let i = first - 1; i >= 0; i--) g += `<span class="cal-day dim">${prevDays - i}</span>`;
  for (let day = 1; day <= days; day++) {
    const cls = ["cal-day"];
    if (day === d.getDate()) cls.push("today");
    if (day === 24) cls.push("ev");
    g += `<span class="${cls.join(" ")}">${day}</span>`;
  }
  const total = first + days;
  for (let day = 1; day <= (7 - total % 7) % 7; day++) g += `<span class="cal-day dim">${day}</span>`;
  $("#calGrid").innerHTML = g;
}

/* notifications sit below the dashboard, whatever its height */
function placeNotifs() {
  const dash = document.querySelector(".dash"), notifs = document.querySelector(".notifs");
  notifs.style.top = (dash.offsetTop + dash.offsetHeight + 22) + "px";
}
placeNotifs();
window.addEventListener("resize", placeNotifs);