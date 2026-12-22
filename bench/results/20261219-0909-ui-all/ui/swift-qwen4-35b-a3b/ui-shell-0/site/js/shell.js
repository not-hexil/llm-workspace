/* ═══════════════════════════════════════════════════════════════
   Horologium shell logic: time, dial, complications, dashboard.
   ═══════════════════════════════════════════════════════════════ */
(function () {
  'use strict';
  const NS = 'http://www.w3.org/2000/svg';
  const $ = (s, r) => (r || document).querySelector(s);
  const el = (n, attrs, parent) => {
    const e = document.createElementNS(NS, n);
    for (const k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  };
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const pad = n => String(n).padStart(2, '0');

  /* ── params ─────────────────────────────────────────────── */
  const q = new URLSearchParams(location.search);
  const wall = clamp(parseInt(q.get('wall') || '1', 10), 1, 3);
  const frozen = /^(\d{1,2}):(\d{2})$/.exec(q.get('time') || '');

  $('#wall').style.backgroundImage = `url("assets/wall-${wall}.jpg")`;

  const base = new Date();
  if (frozen) { base.setHours(+frozen[1], +frozen[2], 0, 0); }

  /* ── helpers ────────────────────────────────────────────── */
  function gearPath(cx, cy, rTip, rRoot, teeth) {
    const p = 2 * Math.PI / teeth, pts = [];
    for (let k = 0; k < teeth; k++) {
      const a = k * p;
      [[rRoot, a], [rTip, a + p * .18], [rTip, a + p * .42], [rRoot, a + p * .6]]
        .forEach(([r, ang]) => pts.push(
          (cx + Math.cos(ang) * r).toFixed(2) + ' ' + (cy + Math.sin(ang) * r).toFixed(2)));
    }
    return 'M' + pts.join('L') + 'Z';
  }
  const polar = (cx, cy, r, deg) => {
    const a = (deg - 90) * Math.PI / 180;
    return [cx + Math.cos(a) * r, cy + Math.sin(a) * r];
  };
  function arcPath(cx, cy, r, a0, a1) {
    const [x0, y0] = polar(cx, cy, r, a0), [x1, y1] = polar(cx, cy, r, a1);
    const large = Math.abs(a1 - a0) > 180 ? 1 : 0;
    return `M${x0.toFixed(2)} ${y0.toFixed(2)} A${r} ${r} 0 ${large} 1 ${x1.toFixed(2)} ${y1.toFixed(2)}`;
  }
  let seed = 7;
  const rnd = () => (seed = (seed * 1103515245 + 12345) % 2147483648) / 2147483648;

  /* ── wallpaper-reactive palette, then build ─────────────── */
  HorologiumPalette.load(`assets/wall-${wall}.jpg`).then(build);

  function build() {
    crest(); ticks(); numerals(); rivets(); guilloche(); gears(); stars(); complications();
    gauges(); wave(); calendar(); world();
    paint(base);
    if (!frozen) setInterval(() => paint(new Date()), 1000);
  }

  function crest() {
    $('#crestGear').setAttribute('d', gearPath(24, 24, 22, 17.5, 10));
  }

  /* mini arc sub-dial used in the flanking complication columns */
  function miniArc(frac) {
    const svg = el('svg', { viewBox: '0 0 60 60' });
    el('circle', { cx: 30, cy: 30, r: 27, fill: 'var(--s-0)', stroke: 'var(--line)', 'stroke-width': 1 }, svg);
    el('path', { d: arcPath(30, 30, 21, -130, 130), fill: 'none', stroke: '#000', 'stroke-width': 5, opacity: .5, 'stroke-linecap': 'round' }, svg);
    el('path', { d: arcPath(30, 30, 21, -130, -130 + 260 * frac), fill: 'none', stroke: 'var(--accent)', 'stroke-width': 4, 'stroke-linecap': 'round' }, svg);
    for (let i = 0; i <= 8; i++) {
      const a = -130 + 32.5 * i;
      const [x0, y0] = polar(30, 30, 26, a), [x1, y1] = polar(30, 30, 23.5, a);
      el('line', { x1: x0, y1: y0, x2: x1, y2: y1, stroke: 'var(--brass-dk)', 'stroke-width': 1, opacity: .7 }, svg);
    }
    const [nx, ny] = polar(30, 30, 17, -130 + 260 * frac);
    el('line', { x1: 30, y1: 30, x2: nx, y2: ny, stroke: 'var(--brass-hi)', 'stroke-width': 1.8, 'stroke-linecap': 'round' }, svg);
    el('circle', { cx: 30, cy: 30, r: 3.2, fill: 'var(--brass)' }, svg);
    return svg;
  }

  function complications() {
    const L = $('#compL'), R = $('#compR');
    const head = (host, t) => {
      const h = document.createElement('div'); h.className = 'comp-h'; h.textContent = t;
      host.appendChild(h);
    };
    const foot = (host, t) => {
      const f = document.createElement('div'); f.className = 'comp-f'; f.textContent = t;
      host.appendChild(f);
    };
    head(L, 'Regulator'); foot(L, 'Swiss lever · 27 jewels');
    head(R, 'Ephemeris'); foot(R, 'Calculated for 56°N');
    const mk = (host, svg, k, v, u) => {
      const d = document.createElement('div'); d.className = 'sub';
      const box = document.createElement('div'); box.className = 'sx';
      box.innerHTML = `<span class="sk">${k}</span><span class="sv">${v}</span>` + (u ? `<span class="su">${u}</span>` : '');
      d.appendChild(svg); d.appendChild(box); host.appendChild(d);
    };
    mk(L, miniArc(.78), 'Reserve', '78 h', 'mainspring');
    mk(L, miniArc(.86), 'Amplitude', '286°', 'beat error 2 ms');
    mk(L, miniArc(.34), 'Torque', '−12 %', 'iso. 5th wheel');
    mk(L, miniArc(.61), 'Temp', '21.4 °C', 'brass balance');

    const info = (ic, k, v, u) => {
      const s = document.createElement('span');
      s.className = 'mi'; s.style.fontSize = '22px'; s.style.color = 'var(--brass)';
      s.style.flex = '0 0 46px'; s.style.textAlign = 'center'; s.textContent = ic;
      mk(R, s, k, v, u);
    };
    info('star', 'Sidereal', '04:12:38', 'local mean');
    info('timelapse', 'Eq. Time', '+6 m 12 s', 'sundial ahead');
    info('wb_twilight', 'Dusk', '16:34', 'civil twilight');
    info('nights_stay', 'Moonrise', '16:42', 'alt. 34°');
  }

  /* ── dial furniture ─────────────────────────────────────── */
  function ticks() {
    const g = $('#gTicks');
    for (let i = 0; i < 60; i++) {
      const major = i % 5 === 0;
      const [x0, y0] = polar(300, 300, major ? 232 : 240, i * 6);
      const [x1, y1] = polar(300, 300, 248, i * 6);
      el('line', {
        x1: x0, y1: y0, x2: x1, y2: y1,
        stroke: major ? 'var(--brass)' : 'var(--brass-dk)',
        'stroke-width': major ? 3 : 1.1,
        opacity: major ? .95 : .55,
        'stroke-linecap': 'round'
      }, g);
    }
    // minute chapter ring dots
    for (let i = 0; i < 60; i += 5) {
      const [x, y] = polar(300, 300, 222, i * 6 + 3);
      el('circle', { cx: x, cy: y, r: 1.5, fill: 'var(--brass-hi)', opacity: .35 }, g);
    }
  }

  const ROMAN = ['XII', 'I', 'II', 'III', 'IIII', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI'];
  function numerals() {
    const g = $('#gNumerals');
    ROMAN.forEach((t, i) => {
      const [x, y] = polar(300, 300, 200, i * 30);
      const e = el('text', {
        x: x, y: y, 'text-anchor': 'middle', 'dominant-baseline': 'central',
        'font-size': i % 3 === 0 ? 27 : 22,
        transform: `rotate(0 ${x} ${y})`
      }, g);
      e.textContent = t;
    });
  }

  function rivets() {
    const g = $('#gRivets');
    for (let i = 0; i < 12; i++) {
      const [x, y] = polar(300, 300, 278, i * 30 + 15);
      el('circle', { cx: x, cy: y, r: 4.4, fill: 'var(--brass-dk)' }, g);
      el('circle', { cx: x - 1, cy: y - 1, r: 2.6, fill: 'var(--brass-hi)', opacity: .55 }, g);
      el('circle', { cx: x, cy: y, r: 4.4, fill: 'none', stroke: '#07080b', 'stroke-width': .8, opacity: .7 }, g);
    }
  }

  function guilloche() {
    const g = $('#guilloche');
    for (let r = 44; r < 236; r += 7) {
      el('circle', { cx: 300, cy: 300, r: r, fill: 'none', stroke: '#fff', 'stroke-width': .5, opacity: .022 }, g);
    }
    for (let i = 0; i < 36; i++) {
      const [x0, y0] = polar(300, 300, 120, i * 10);
      const [x1, y1] = polar(300, 300, 236, i * 10);
      el('line', { x1: x0, y1: y0, x2: x1, y2: y1, stroke: '#fff', 'stroke-width': .5, opacity: .012 }, g);
    }
  }

  function gears() {
    const g = $('#gGears');
    const defs = [
      { x: 62, y: 74, rt: 66, rr: 54, t: 14, dur: 68, dir: 1 },
      { x: 538, y: 534, rt: 58, rr: 46, t: 12, dur: 54, dir: -1 },
      { x: 540, y: 78, rt: 36, rr: 28, t: 10, dur: 38, dir: -1 },
      { x: 66, y: 536, rt: 30, rr: 23, t: 9, dur: 32, dir: 1 }
    ];
    defs.forEach((d, i) => {
      const grp = el('g', { class: 'gear-spin' + (d.dir < 0 ? ' rev' : '') }, g);
      grp.style.setProperty('--dur', d.dur + 's');
      grp.style.transformOrigin = d.x + 'px ' + d.y + 'px';
      el('path', { d: gearPath(d.x, d.y, d.rt, d.rr, d.t), fill: 'none', stroke: 'url(#brass)', 'stroke-width': 2.2, opacity: .55 }, grp);
      el('path', { d: gearPath(d.x, d.y, d.rr * .92, d.rr * .8, Math.max(6, d.t - 4)), fill: 'none', stroke: 'var(--brass-dk)', 'stroke-width': 1.2, opacity: .5 }, grp);
      el('circle', { cx: d.x, cy: d.y, r: d.rr * .34, fill: 'none', stroke: 'var(--brass)', 'stroke-width': 1.6, opacity: .5 }, grp);
      el('circle', { cx: d.x, cy: d.y, r: 3, fill: 'var(--brass-hi)', opacity: .5 }, grp);
      for (let k = 0; k < 4; k++) {
        const [x, y] = polar(d.x, d.y, d.rr * .62, k * 90 + i * 22);
        el('line', { x1: d.x, y1: d.y, x2: x, y2: y, stroke: 'var(--brass-dk)', 'stroke-width': 1.6, opacity: .45 }, grp);
      }
    });
  }

  function stars() {
    const g = $('#moonStars');
    for (let i = 0; i < 16; i++) {
      const a = rnd() * 360, r = 8 + rnd() * 34;
      const [x, y] = polar(0, 0, r, a);
      el('circle', { cx: x.toFixed(1), cy: y.toFixed(1), r: (0.7 + rnd() * 1.1).toFixed(2), fill: '#fff', opacity: (.3 + rnd() * .6).toFixed(2) }, g);
    }
  }

  /* ── moon phase ─────────────────────────────────────────── */
  const SYNODIC = 29.530588853;
  const EPOCH = Date.UTC(2000, 0, 6, 18, 14);
  function moonPhase(d) {
    const days = (d.getTime() - EPOCH) / 86400000;
    return (((days % SYNODIC) + SYNODIC) % SYNODIC) / SYNODIC;
  }
  function moonPath(t, r) {
    const rx = Math.abs(Math.cos(2 * Math.PI * t)) * r;
    const waxing = t < .5;
    return waxing
      ? `M0 ${-r} A${r} ${r} 0 0 1 0 ${r} A${rx.toFixed(2)} ${r} 0 0 ${t < .25 ? 0 : 1} 0 ${-r} Z`
      : `M0 ${-r} A${r} ${r} 0 0 0 0 ${r} A${rx.toFixed(2)} ${r} 0 0 ${t > .75 ? 1 : 0} 0 ${-r} Z`;
  }
  function moonName(t) {
    if (t < .03 || t > .97) return 'New Moon';
    if (t < .22) return 'Waxing Crescent';
    if (t < .28) return 'First Quarter';
    if (t < .47) return 'Waxing Gibbous';
    if (t < .53) return 'Full Moon';
    if (t < .72) return 'Waning Gibbous';
    if (t < .78) return 'Last Quarter';
    return 'Waning Crescent';
  }

  /* ── time ───────────────────────────────────────────────── */
  const MON = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
    'August', 'September', 'October', 'November', 'December'];
  const DOW = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

  function paint(d) {
    const h = d.getHours(), m = d.getMinutes(), s = d.getSeconds();
    $('#hourHand').setAttribute('transform', `rotate(${(h % 12 + m / 60) * 30} 300 300)`);
    $('#minHand').setAttribute('transform', `rotate(${(m + s / 60) * 6} 300 300)`);
    $('#secHand').setAttribute('transform', `rotate(${s * 6} 300 300)`);
    $('#digital').textContent = `${pad(h)}:${pad(m)}:${pad(s)}`;
    $('#dateNum').textContent = d.getDate();
    $('#dateLong').textContent = `${DOW[d.getDay()].slice(0, 3)} · ${d.getDate()} ${MON[d.getMonth()].slice(0, 3)}`;

    const t = moonPhase(d);
    $('#moonLit').setAttribute('d', moonPath(t, 38));
    $('#moonName').textContent = moonName(t);
    worldPaint(d);
  }

  /* ── gauges ─────────────────────────────────────────────── */
  function gauge(label, value, unit, accentVar) {
    const wrap = document.createElement('div');
    wrap.className = 'gauge';
    const svg = el('svg', { viewBox: '0 0 100 100' });
    wrap.appendChild(svg);
    const v = document.createElement('div'); v.className = 'gv'; v.textContent = value + unit;
    const l = document.createElement('div'); l.className = 'gl'; l.textContent = label;
    wrap.appendChild(v); wrap.appendChild(l);

    el('circle', { cx: 50, cy: 50, r: 42, fill: 'var(--s-0)', stroke: 'var(--line)', 'stroke-width': 1 }, svg);
    el('path', { d: arcPath(50, 50, 33, -135, 135), fill: 'none', stroke: '#000', 'stroke-width': 7, opacity: .55, 'stroke-linecap': 'round' }, svg);
    el('path', { d: arcPath(50, 50, 33, -135, -135 + 270 * value / 100), fill: 'none', stroke: `var(${accentVar})`, 'stroke-width': 6, 'stroke-linecap': 'round' }, svg);
    for (let i = 0; i <= 10; i++) {
      const a = -135 + 27 * i;
      const [x0, y0] = polar(50, 50, 41, a), [x1, y1] = polar(50, 50, i % 5 === 0 ? 36 : 38.5, a);
      el('line', { x1: x0, y1: y0, x2: x1, y2: y1, stroke: 'var(--brass-dk)', 'stroke-width': i % 5 === 0 ? 1.4 : .9, opacity: .7 }, svg);
    }
    const ang = -135 + 270 * value / 100;
    const [nx, ny] = polar(50, 50, 27, ang);
    el('line', { x1: 50, y1: 50, x2: nx, y2: ny, stroke: 'var(--brass-hi)', 'stroke-width': 2, 'stroke-linecap': 'round' }, svg);
    el('circle', { cx: 50, cy: 50, r: 4.6, fill: 'url(#brassV)' }, svg);
    el('circle', { cx: 50, cy: 50, r: 1.7, fill: '#0b0d12' }, svg);
    return wrap;
  }

  function gauges() {
    const host = $('#gauges');
    host.appendChild(gauge('CPU', 34, '%', '--accent'));
    host.appendChild(gauge('Memory', 62, '%', '--brass'));
    host.appendChild(gauge('Core', 47, '°', '--accent-2'));
  }

  /* ── waveform ───────────────────────────────────────────── */
  function wave() {
    const host = $('#wave');
    for (let i = 0; i < 34; i++) {
      const b = document.createElement('i');
      const v = .25 + Math.abs(Math.sin(i * .7)) * .55 + rnd() * .2;
      b.style.height = (v * 100).toFixed(0) + '%';
      b.style.opacity = (i < 14 ? .95 : .45).toString();
      host.appendChild(b);
    }
  }

  /* ── calendar ───────────────────────────────────────────── */
  function calendar() {
    const d = base, y = d.getFullYear(), mo = d.getMonth();
    $('#calTitle').textContent = MON[mo];
    const grid = $('#calGrid');
    ['M', 'T', 'W', 'T', 'F', 'S', 'S'].forEach(w => {
      const e = document.createElement('span'); e.className = 'dow'; e.textContent = w; grid.appendChild(e);
    });
    const first = (new Date(y, mo, 1).getDay() + 6) % 7;      // monday-first
    const dim = new Date(y, mo + 1, 0).getDate();
    const prev = new Date(y, mo, 0).getDate();
    const events = [18, 24];
    for (let i = 0; i < 42; i++) {
      const cell = document.createElement('span');
      cell.className = 'cd';
      const n = i - first + 1;
      if (n < 1) { cell.textContent = prev + n; cell.classList.add('dim'); }
      else if (n > dim) { cell.textContent = n - dim; cell.classList.add('dim'); }
      else {
        cell.textContent = n;
        if (events.includes(n)) cell.classList.add('ev');
        if (n === d.getDate()) cell.classList.add('today');
      }
      grid.appendChild(cell);
    }
  }

  /* ── world time ─────────────────────────────────────────── */
  const CITIES = [{ n: 'LONDON', o: 0 }, { n: 'VIENNA', o: 1 }, { n: 'KYOTO', o: 9 }];
  function world() {
    const host = $('#worldRow');
    CITIES.forEach((c, i) => {
      const w = document.createElement('div'); w.className = 'wc';
      const svg = el('svg', { viewBox: '0 0 100 100' }); w.appendChild(svg);
      el('circle', { cx: 50, cy: 50, r: 46, fill: 'var(--s-0)', stroke: 'var(--line)', 'stroke-width': 1 }, svg);
      for (let k = 0; k < 12; k++) {
        const [x0, y0] = polar(50, 50, 40, k * 30), [x1, y1] = polar(50, 50, k % 3 === 0 ? 34 : 37, k * 30);
        el('line', { x1: x0, y1: y0, x2: x1, y2: y1, stroke: 'var(--brass-dk)', 'stroke-width': k % 3 === 0 ? 1.6 : .9, opacity: .8 }, svg);
      }
      const hh = el('line', { x1: 50, y1: 50, x2: 50, y2: 32, stroke: 'var(--brass-hi)', 'stroke-width': 2.6, 'stroke-linecap': 'round', class: 'wh' }, svg);
      const mm = el('line', { x1: 50, y1: 50, x2: 50, y2: 22, stroke: 'var(--text)', 'stroke-width': 1.6, 'stroke-linecap': 'round', class: 'wm' }, svg);
      el('circle', { cx: 50, cy: 50, r: 2.6, fill: i === 0 ? 'var(--accent)' : 'var(--brass)' }, svg);
      const n = document.createElement('div'); n.className = 'cn'; n.textContent = c.n;
      const t = document.createElement('div'); t.className = 'ct'; t.textContent = '--:--';
      w.appendChild(n); w.appendChild(t);
      host.appendChild(w);
      c._hh = hh; c._mm = mm; c._t = t;
    });
    worldPaint(base);
  }
  function worldPaint(d) {
    if (!CITIES[0]._hh) return;
    const utc = d.getTime() + d.getTimezoneOffset() * 60000;
    CITIES.forEach(c => {
      const t = new Date(utc + c.o * 3600000);
      const h = t.getHours(), m = t.getMinutes();
      c._hh.setAttribute('transform', `rotate(${(h % 12 + m / 60) * 30} 50 50)`);
      c._mm.setAttribute('transform', `rotate(${m * 6} 50 50)`);
      c._t.textContent = `${pad(h)}:${pad(m)}`;
    });
  }
})();