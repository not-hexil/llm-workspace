/* ════════════════════════════════════════════════════════════════
   HOROLOGIUM — shell logic
   Wallpaper-reactive palette · live/frozen clock · dashboard
   ════════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  const NS = 'http://www.w3.org/2000/svg';
  const qs = (s, r) => (r || document).querySelector(s);
  const qsa = (s, r) => Array.from((r || document).querySelectorAll(s));

  /* ── URL params ─────────────────────────────────────────── */
  const params = new URLSearchParams(location.search);
  const wall = Math.min(3, Math.max(1, Number(params.get('wall')) || 1));
  const timeParam = params.get('time'); // "HH:MM" or null
  const frozen = /^\d{2}:\d{2}$/.test(timeParam || '');

  const url = new URL(location.href);

  /* ── Colour helpers ─────────────────────────────────────── */
  function hsl(h, s, l) { return [h, s, l]; }
  function hslToRgb(h, s, l) {
    const c = (1 - Math.abs(2 * l - 1)) * s;
    const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
    const m = l - c / 2;
    let r = 0, g = 0, b = 0;
    if (h < 60) [r, g, b] = [c, x, 0];
    else if (h < 120) [r, g, b] = [x, c, 0];
    else if (h < 180) [r, g, b] = [0, c, x];
    else if (h < 240) [r, g, b] = [0, x, c];
    else if (h < 300) [r, g, b] = [x, 0, c];
    else [r, g, b] = [c, 0, x];
    return [Math.round((r + m) * 255), Math.round((g + m) * 255), Math.round((b + m) * 255)];
  }
  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b);
    const l = (max + min) / 2;
    if (max === min) return [0, 0, l];
    const d = max - min;
    const s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    let h = 0;
    if (max === r) h = 60 * (((g - b) / d) % 6);
    else if (max === g) h = 60 * ((b - r) / d + 2);
    else h = 60 * ((r - g) / d + 4);
    if (h < 0) h += 360;
    return [h, s, l];
  }
  function css(a) { return `rgb(${a[0]},${a[1]},${a[2]})`; }
  function mix(a, b, t) { return [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t]; }
  function rgb(a) { return a; }
  function alpha(c, a) { return `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`; }

  /* ── Wallpaper + palette derivation ─────────────────────── */
  const wallpaper = qs('#wallpaper');
  wallpaper.style.backgroundImage = `url("assets/wall-${wall}.jpg")`;

  function derivePalette(img) {
    const W = 60, H = 34;
    const cv = document.createElement('canvas');
    cv.width = W; cv.height = H;
    const ctx = cv.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, W, H);
    const data = ctx.getImageData(0, 0, W, H).data;

    let avgR = 0, avgG = 0, avgB = 0, n = 0;
    // bins: 36 buckets by hue 10°
    const bins = new Array(36).fill(null).map(() => ({ w: 0, r: 0, g: 0, b: 0 }));
    for (let i = 0; i < data.length; i += 4) {
      const r = data[i], g = data[i + 1], b = data[i + 2];
      avgR += r; avgG += g; avgB += b; n++;
      const [h, s, l] = rgbToHsl(r, g, b);
      if (s < 0.14 || l < 0.06 || l > 0.94) continue; // skip near-grey/near-black/near-white
      const weight = (0.25 + s) * (0.3 + Math.sin(l * Math.PI));
      const bin = Math.round(h / 10) % 36;
      bins[bin].w += weight;
      bins[bin].r += r * weight; bins[bin].g += g * weight; bins[bin].b += b * weight;
    }
    avgR /= n; avgG /= n; avgB /= n;

    const sorted = [...bins].map((b, i) => ({ i, ...b })).filter(b => b.w > 0).sort((a, b) => b.w - a.w);

    const clean = (bin, { sMin, lTarget }) => {
      const [h, s, l] = rgbToHsl(bin.r / bin.w, bin.g / bin.w, bin.b / bin.w);
      const s2 = Math.min(0.82, Math.max(sMin, s));
      return hslToRgb(h, s2, lTarget);
    };

    const binsUsed = new Set();
    const pick = (sMin, lTarget) => {
      for (const bin of sorted) {
        if (binsUsed.has(bin.i)) continue;
        let far = true;
        for (const used of binsUsed) {
          const dh = Math.abs(bin.i - used);
          if (Math.min(dh, 36 - dh) < 4) { far = false; break; }
        }
        if (!far) continue;
        binsUsed.add(bin.i);
        return clean(bin, { sMin, lTarget });
      }
      return null;
    };

    let accent = pick(0.42, 0.64) || hslToRgb(38, 0.55, 0.64);
    let accent2 = pick(0.28, 0.66) || hslToRgb(195, 0.4, 0.68);

    // ensure accent2 differs from accent
    const [ha] = rgbToHsl(accent[0], accent[1], accent[2]);
    let [hb] = rgbToHsl(accent2[0], accent2[1], accent2[2]);
    if (Math.min(Math.abs(ha - hb), 360 - Math.abs(ha - hb)) < 30) {
      hb = (ha + 150) % 360;
      accent2 = hslToRgb(hb, 0.42, 0.68);
    }

    const avg = [avgR, avgG, avgB];
    // dark tinted surfaces: push toward near-black, keep a hint of the wallpaper hue
    const tint = [avgR * 0.55, avgG * 0.55, avgB * 0.55];
    const surfaceBase = mix([17, 16, 22], tint, 0.22);
    const surfaceHi = mix(surfaceBase, [255, 255, 255], 0.055);
    const surfaceLow = mix(surfaceBase, [0, 0, 0], 0.30);
    const deep = mix(surfaceBase, [0, 0, 0], 0.42);

    return {
      accent, accent2,
      glow: alpha(accent, 0.45),
      accentDeep: mix(accent, [0, 0, 0], 0.42),
      surface: surfaceBase,
      surfaceHi,
      surface: surfaceBase,
      surfaceLow,
      deep,
      tint,
      avg,
    };
  }

  function applyPalette(p) {
    const root = document.documentElement.style;
    root.setProperty('--accent', css(p.accent));
    root.setProperty('--accent-2', css(p.accent2));
    root.setProperty('--glow', p.glow);
    root.setProperty('--accent-deep', css(p.accentDeep));
    root.setProperty('--surface', css(p.surface));
    root.setProperty('--surface-2', css(p.surfaceHi));
    root.setProperty('--surface-3', css(p.deep));
  }

  const img = new Image();
  img.onload = () => {
    const palette = derivePalette(img);
    applyPalette(palette);
  };
  img.src = `assets/wall-${wall}.jpg`;

  /* ── Geometry helpers ───────────────────────────────────── */
  const polar = (cx, cy, r, deg) => {
    const a = (deg - 90) * Math.PI / 180;
    return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
  };
  function svgEl(name, attrs, parent) {
    const el = document.createElementNS(NS, name);
    for (const k in attrs) el.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(el);
    return el;
  }

  /* ── Clock face construction ────────────────────────────── */
  const CX = 320, CY = 336;

  function buildFace() {
    // numerals
    const numerals = ['XII', 'I', 'II', 'III', 'IIII', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI'];
    const gN = qs('#numerals');
    for (let i = 0; i < 12; i++) {
      const [x, y] = polar(CX, CY, 176, i * 30);
      const t = svgEl('text', {
        x, y,
        'text-anchor': 'middle',
        'dominant-baseline': 'central',
        'font-family': "'Cinzel', serif",
        'font-size': '26',
        'font-weight': i === 0 ? 700 : 500,
        'letter-spacing': '1.5',
        fill: i === 0 ? '#e2bd6a' : '#cdbd96',
        'fill-opacity': i === 0 ? '1' : '0.9',
      }, gN);
      t.textContent = numerals[i];
    }
    // ticks
    const gT = qs('#ticks');
    for (let i = 0; i < 60; i++) {
      const five = i % 5 === 0;
      const [x1, y1] = polar(CX, CY, 234, i * 6);
      const [x2, y2] = polar(CX, CY, five ? 202 : 218, i * 6);
      svgEl('line', {
        x1, y1, x2, y2,
        stroke: five ? '#d4b15e' : '#9d8f6f',
        'stroke-width': five ? 4.4 : 1.7,
        'stroke-linecap': 'round',
        'stroke-opacity': five ? 0.95 : 0.5,
      }, gT);
    }
    // rivets
    const gR = qs('#rivets');
    for (let i = 0; i < 12; i++) {
      const [x, y] = polar(CX, CY, 274, i * 30 + 15);
      svgEl('circle', { cx: x, cy: y, r: 9.5, fill: 'url(#brassRadial)', stroke: '#241a0c', 'stroke-width': 1.6 }, gR);
      svgEl('circle', { cx: x - 2.4, cy: y - 2.6, r: 2.6, fill: '#ffffff', opacity: 0.55 }, gR);
    }
    // crown gear + launcher gear
    qs('#crownGear').innerHTML = gearSvgInner(14, 46, 32, 13, 5, '#caa24e', '#7c5d26');
    qs('#launcherGear').innerHTML = gearSvgInner(12, 46, 31, 13, 5, '#2c2008', '#2c2008');
    const tiny = qs('#tinyGear');
    if (tiny) tiny.innerHTML = gearSvgInner(10, 46, 31, 12, 5, '#d4b15e', '#d4b15e');

    // moon
    const moon = qs('#moon');
    const mg = svgEl('g', { transform: 'translate(320 216)' }, moon);
    svgEl('circle', { r: 32, fill: '#0b0a10', stroke: 'url(#brassOuter)', 'stroke-width': 3.2 }, mg);
    svgEl('circle', { r: 25.5, fill: '#151221' }, mg);
    const clip = svgEl('clipPath', { id: 'moonClip' }, mg);
    svgEl('circle', { r: 25.5, fill: '#151221' }, clip);
    const lit = svgEl('path', { id: 'moonLit', fill: 'url(#moonGlow)', d: '' }, mg);
    lit.setAttribute('clip-path', 'url(#moonClip)');
    svgEl('circle', { r: 25.5, fill: 'none', stroke: '#ffffff22', 'stroke-width': 1.2 }, mg);

    // date plate
    const date = qs('#dateWin');
    const dg = svgEl('g', { transform: 'translate(320 452)' }, date);
    svgEl('rect', { x: -51, y: -22, width: 102, height: 44, rx: 12, fill: '#0f0d15', stroke: 'url(#brassOuter)', 'stroke-width': 2.4 }, dg);
    svgEl('rect', { x: -47, y: -18, width: 94, height: 36, rx: 9, fill: 'none', stroke: '#000', 'stroke-opacity': 0.45, 'stroke-width': 1.2 }, dg);
    const day = svgEl('text', { x: 0, y: -3, 'text-anchor': 'middle', 'font-family': "'Fraunces', Georgia, serif", 'font-size': '22', 'font-weight': '600', fill: '#ece2c8' }, dg);
    day.id = 'dateDay';
    const mon = svgEl('text', { x: 0, y: 13, 'text-anchor': 'middle', 'font-family': "'Cinzel', serif", 'font-size': '8.5', 'font-weight': '600', 'letter-spacing': '2.4', fill: '#a99c78' }, dg);
    mon.id = 'dateMonth';
  }

  function gearSvgInner(teeth, rOuter, rRoot, hole, spokes, fill, holeFill) {
    const cx = 50, cy = 50;
    const step = 2 * Math.PI / teeth;
    const w = step * 0.42;
    const pt = (r, a) => `${(cx + r * Math.cos(a)).toFixed(2)} ${(cy + r * Math.sin(a)).toFixed(2)}`;
    let d = '';
    for (let i = 0; i < teeth; i++) {
      const c = i * step;
      const rStart = c - step / 2, toothA = c - w / 2, toothB = c + w / 2, rEnd = c + step / 2;
      d += (i === 0 ? 'M' : 'L') + pt(rRoot, rStart);
      d += ' L' + pt(rRoot, toothA);
      d += ' L' + pt(rOuter, toothA);
      d += ' L' + pt(rOuter, toothB);
      d += ' L' + pt(rRoot, toothB);
      d += ' L' + pt(rRoot, rEnd);
    }
    d += 'Z';
    const hole2 = hole + 4;
    let spokesEls = '';
    for (let i = 0; i < spokes; i++) {
      const a = (i / spokes) * 2 * Math.PI + Math.PI / 4;
      const [x1, y1] = [cx + hole2 * Math.cos(a), cy + hole2 * Math.sin(a)];
      const [x2, y2] = [cx + (rRoot - 4) * Math.cos(a), cy + (rRoot - 4) * Math.sin(a)];
      spokesEls += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="${fill}" stroke-width="4" stroke-linecap="round"/>`;
    }
    return `<path d="${d}" fill="${fill}"/>` +
      `<circle cx="50" cy="50" r="${rRoot - 4}" fill="${holeFill}" opacity="0.96"/>` +
      spokesEls +
      `<circle cx="50" cy="50" r="${hole2}" fill="none" stroke="${fill}" stroke-width="2.4"/>` +
      `<circle cx="50" cy="50" r="${hole}" fill="${holeFill}"/>` +
      `<circle cx="50" cy="50" r="${hole}" fill="none" stroke="${fill}" stroke-width="2"/>` +
      `<circle cx="50" cy="50" r="4.5" fill="${fill}"/>`;
  }

  /* ── Moon phase ─────────────────────────────────────────── */
  const SYNODIC = 29.53058867;
  const KNOWN_NEW = Date.UTC(2000, 0, 6, 18, 14);
  function moonPhase(d) {
    const days = (d.getTime() - KNOWN_NEW) / 86400000;
    let p = (days / SYNODIC) % 1;
    if (p < 0) p += 1;
    return p;
  }
  function moonPath(p, r) {
    const rx = Math.max(0.2, r * Math.abs(Math.cos(2 * Math.PI * p)));
    const waxing = p < 0.5;
    if (waxing) {
      if (p < 0.25) return `M 0 ${-r} A ${r} ${r} 0 0 1 0 ${r} A ${rx} ${rx} 0 0 0 0 ${-r} Z`;
      return `M 0 ${-r} A ${r} ${r} 0 0 1 0 ${r} A ${rx} ${rx} 0 0 1 0 ${-r} Z`;
    }
    if (p < 0.75) return `M 0 ${-r} A ${r} ${r} 0 0 0 0 ${r} A ${rx} ${rx} 0 0 0 0 ${-r} Z`;
    return `M 0 ${-r} A ${r} ${r} 0 0 0 0 ${r} A ${rx} ${rx} 0 0 1 0 ${-r} Z`;
  }
  function phaseName(p) {
    const names = ['New Moon', 'Waxing Crescent', 'First Quarter', 'Waxing Gibbous', 'Full Moon', 'Waning Gibbous', 'Last Quarter', 'Waning Crescent'];
    return names[Math.floor(((p + 1 / 16) % 1) * 8) % 8];
  }

  /* ── Gauges ─────────────────────────────────────────────── */
  function gaugeSvg(value, max, label, display, opts) {
    opts = opts || {};
    const frac = Math.min(1, Math.max(0, value / max));
    const cx = 50, cy = 50, r = 34;
    const a0 = -135, a1 = 135;
    const ang = a0 + (a1 - a0) * frac;
    const pt = (r, deg) => {
      const a = (deg - 90) * Math.PI / 180;
      return [cx + r * Math.cos(a), cy + r * Math.sin(a)];
    };
    const arc = (r, from, to) => {
      const [x1, y1] = pt(r, from), [x2, y2] = pt(r, to);
      const large = (to - from) > 180 ? 1 : 0;
      return `M ${x1.toFixed(1)} ${y1.toFixed(1)} A ${r} ${r} 0 ${large} 1 ${x2.toFixed(1)} ${y2.toFixed(1)}`;
    };
    let ticks = '';
    for (let i = 0; i <= 8; i++) {
      const a = a0 + (a1 - a0) * (i / 8);
      const [x1, y1] = pt(r - 6.5, a), [x2, y2] = pt(r - 2.5, a);
      ticks += `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="#d4b15e" stroke-opacity="0.55" stroke-width="1.6" stroke-linecap="round"/>`;
    }
    const [nx, ny] = pt(r - 10, ang);
    const disp = display || value;
    return `
      <div class="gauge">
        <svg viewBox="0 0 100 100" role="img" aria-label="${label}: ${disp}%">
          <path d="${arc(r, a0, a1)}" fill="none" stroke="rgba(255,255,255,0.09)" stroke-width="6" stroke-linecap="round"/>
          <path d="${arc(r, a0, ang)}" fill="none" stroke="var(--accent)" stroke-width="6" stroke-linecap="round"/>
          ${ticks}
          <line x1="50" y1="50" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="#f0e6cd" stroke-width="2.6" stroke-linecap="round"/>
          <circle cx="50" cy="50" r="6.5" fill="url(#brassRadial)" stroke="#241a0c" stroke-width="1.6"/>
        </svg>
        <div class="gauge-name">${label}</div>
        <div class="gauge-value">${disp}</div>
      </div>`;
  }

  function buildGauges() {
    qs('#gauges').innerHTML =
      gaugeSvg(34, 100, 'CPU Load', '34%') +
      gaugeSvg(72, 100, 'Memory', '72%') +
      gaugeSvg(41, 100, 'Core Temp', '41°C');
  }

  /* ── Calendar ───────────────────────────────────────────── */
  const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
  const DAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

  function buildCalendar(d) {
    const y = d.getFullYear(), m = d.getMonth(), today = d.getDate();
    qs('#calMonth').textContent = MONTHS[m];
    const first = new Date(y, m, 1);
    const startOffset = (first.getDay() + 6) % 7; // Mon=0
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const daysInPrev = new Date(y, m, 0).getDate();
    const cells = [];
    cells.push(...DAYS.map(day => `<div class="cal-wday">${day.slice(0, 1)}</div>`));
    const total = Math.ceil((startOffset + daysInMonth) / 7) * 7;
    for (let i = 0; i < total; i++) {
      const dayNum = i - startOffset + 1;
      let cls = 'cal-day';
      let label = dayNum;
      if (dayNum < 1) { cls += ' other'; label = daysInPrev + dayNum; }
      else if (dayNum > daysInMonth) { cls += ' other'; label = dayNum - daysInMonth; }
      if (dayNum === today) cls += ' today';
      cells.push(`<div class="${cls}">${label}</div>`);
    }
    qs('#calendarGrid').innerHTML = cells.join('');
    qs('#dashDate').textContent = d.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long', year: 'numeric' });
  }

  /* ── Time ───────────────────────────────────────────────── */
  function nowDate() {
    const d = new Date();
    if (frozen) {
      const [h, m] = timeParam.split(':').map(Number);
      d.setHours(h, m, 0, 0);
    }
    return d;
  }
  const NIGHTS = { };

  function applyTime(d) {
    const h = d.getHours(), m = d.getMinutes(), s = frozen ? 0 : d.getSeconds();
    const hourDeg = (h % 12) * 30 + m * 0.5 + s * (0.5 / 60);
    const minuteDeg = m * 6 + s * 0.1;
    const secondDeg = s * 6;
    qs('#hourHand').setAttribute('transform', `rotate(${hourDeg} ${CX} ${CY})`);
    qs('#minuteHand').setAttribute('transform', `rotate(${minuteDeg} ${CX} ${CY})`);
    qs('#secondHand').setAttribute('transform', `rotate(${secondDeg} ${CX} ${CY})`);

    const hh = String(h).padStart(2, '0'), mm = String(m).padStart(2, '0');
    qs('#clockTime').textContent = `${hh}:${mm}`;

    const phase = moonPhase(d);
    qs('#clockPhase').textContent = phaseName(phase);
    const lit = qs('#moonLit');
    if (lit) lit.setAttribute('d', moonPath(phase, 25.5));

    // date plate
    const dayEl = qs('#dateDay'), monEl = qs('#dateMonth');
    if (dayEl) dayEl.textContent = String(d.getDate()).padStart(2, '0');
    if (monEl) monEl.textContent = d.toLocaleDateString('en-GB', { month: 'short', year: 'numeric' }).toUpperCase();

    // caption date
    qs('#clockDate').textContent = d.toLocaleDateString('en-GB', { weekday: 'long', day: 'numeric', month: 'long' });

    // world clocks
    const utc = d.getTime() + d.getTimezoneOffset() * 60000;
    const zones = [
      ['tz-london', 0, 'GMT'],
      ['tz-newyork', -5, 'GMT−5'],
      ['tz-tokyo', 9, 'GMT+9'],
    ];
    for (const [id, off] of zones) {
      const t = new Date(utc + off * 3600000);
      qs('#' + id).textContent = `${String(t.getUTCHours()).padStart(2, '0')}:${String(t.getUTCMinutes()).padStart(2, '0')}`;
    }
  }

  /* ── Workspace selection ────────────────────────────────── */
  qsa('.ws').forEach(btn => {
    btn.addEventListener('click', () => {
      qsa('.ws').forEach(b => b.classList.toggle('active', b === btn));
    });
  });

  /* ── Notifications ──────────────────────────────────────── */
  const notifs = qsa('.notif');
  function refreshNotifCount() {
    const visible = qsa('.notif:not(.gone)').length;
    const count = qs('#notifCount');
    if (count) count.textContent = String(visible);
    const empty = qs('.notif-empty');
    if (visible === 0 && !empty) {
      const el = document.createElement('div');
      el.className = 'notif-empty';
      el.textContent = 'All quiet — nothing to remark upon.';
      qs('.notifications').appendChild(el);
    } else if (visible > 0 && empty) empty.remove();
  }
  qsa('.notif-x').forEach(btn => {
    btn.addEventListener('click', () => {
      const card = btn.closest('.notif');
      if (card) card.classList.add('gone');
      refreshNotifCount();
    });
  });
  const clear = qs('#notifClear');
  if (clear) clear.addEventListener('click', () => {
    qsa('.notif').forEach(c => c.classList.add('gone'));
    refreshNotifCount();
  });
  refreshNotifCount();

  /* ── Media play toggle ──────────────────────────────────── */
  qsa('.ctrl.play').forEach(btn => {
    btn.addEventListener('click', () => {
      const icon = btn.querySelector('.ms');
      if (!icon) return;
      const playing = icon.textContent.trim() === 'pause';
      icon.textContent = playing ? 'play_arrow' : 'pause';
      btn.setAttribute('aria-label', playing ? 'Play' : 'Pause');
    });
  });

  /* ── Dashboard ──────────────────────────────────────────── */
  const dashboard = qs('#dashboard');
  const scrim = qs('#scrim');
  const launcher = qs('#launcherBtn');
  const closeDash = () => {
    if (!dashboard) return;
    dashboard.hidden = true;
    if (scrim) scrim.hidden = true;
    if (launcher) launcher.classList.remove('open');
  };
  const openDash = () => {
    if (!dashboard) return;
    dashboard.hidden = false;
    if (scrim) scrim.hidden = false;
    if (launcher) launcher.classList.add('open');
  };
  if (launcher) launcher.addEventListener('click', () => {
    dashboard.hidden ? openDash() : closeDash();
  });
  const dashClose = qs('#dashClose');
  if (dashClose) dashClose.addEventListener('click', closeDash);
  if (scrim) scrim.addEventListener('click', closeDash);
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') closeDash();
  });

  /* ── Init ───────────────────────────────────────────────── */
  buildFace();
  buildCalendar(nowDate());
  buildGauges();

  const live = nowDate();
  applyTime(live);
  if (!frozen) {
    setInterval(() => applyTime(nowDate()), 1000);
  }
})();
