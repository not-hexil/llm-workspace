/* Horologium — runtime shell
   - Samples the wallpaper itself for a Material-You-like accent palette
   - Renders the horological centrepiece (hands, complications, gauges)
   - Frozen via ?time=HH:MM (deterministic screenshots); otherwise live
*/
(function () {
  'use strict';

  const params = new URLSearchParams(location.search);
  const wallParam = params.get('wall');
  const wall = ['1', '2', '3'].includes(wallParam) ? wallParam : '1';
  const timeParam = params.get('time');
  const frozen = timeParam && /^([01]\d|2[0-3]):[0-5]\d$/.test(timeParam) ? timeParam : null;

  const $ = (s) => document.querySelector(s);
  const $$ = (s) => Array.from(document.querySelectorAll(s));

  /* ---------------- wallpaper + palette sampling ---------------- */

  const wallImg = $('#wallImg');
  wallImg.src = 'assets/wall-' + wall + '.jpg';

  function hslToHsl(r, g, b) {
    const a = r / 255, c = g / 255, d = b / 255;
    const max = Math.max(a, c, d), min = Math.min(a, c, d);
    const v = max;
    let s = max === 0 ? 0 : (max - min) / max;
    const l = (max + min) / 2;
    let h = 0;
    if (max !== min) {
      const dd = max - min;
      if (max === a) h = ((c - d) / dd) % 6;
      else if (max === c) h = (d - a) / dd + 2;
      else h = (a - c) / dd + 4;
      h *= 60;
      if (h < 0) h += 360;
    }
    return [h, s, l, v];
  }

  function applyPalette() {
    return new Promise((resolve) => {
      const img = new Image();
      img.onload = () => {
        try {
          const W = 128, H = 72;
          const canvas = document.createElement('canvas');
          canvas.width = W; canvas.height = H;
          const ctx = canvas.getContext('2d', { willReadFrequently: true });
          ctx.drawImage(img, 0, 0, W, H);
          const data = ctx.getImageData(0, 0, W, H).data;
          const bins = new Array(12).fill(0);
          let tot = 0, satSum = 0, satVal = 0;
          for (let i = 0; i < data.length; i += 4) {
            const [h, s, l, v] = hslToHsl(data[i], data[i + 1], data[i + 2]);
            if (v < 0.12 || s < 0.06) continue;
            const w = s * v;
            const bin = Math.floor(h / 30) % 12;
            bins[bin] += w;
            tot += w;
            satSum += s * w; satVal += w;
          }
          if (tot <= 0) { resolve(null); return; }
          // dominant + secondary
          const sorted = bins.map((w, i) => [w, i]).sort((a, b) => b[0] - a[0]);
          const dom = sorted[0];
          let sec = null;
          for (let k = 1; k < sorted.length; k++) {
            const [w, i] = sorted[k];
            if (w >= 0.34 * dom[0]) {
              const dH = Math.min(Math.abs(i * 30 - dom[1] * 30), 360 - Math.abs(i * 30 - dom[1] * 30));
              if (dH >= 30) { sec = { w, i }; break; }
            }
          }
          const avgSat = satVal > 0 ? satSum / satVal : 0.3;
          const Hue = dom[1] * 30 + 15;
          const accentS = Math.min(0.66, Math.max(0.5, 0.46 + avgSat * 0.4));
          const accent = `hsl(${Hue} ${accentS * 100}% 66%)`;
          const root = document.documentElement.style;
          root.setProperty('--a', accent);
          root.setProperty('--a-soft', `hsl(${Hue} ${Math.min(0.9, accentS + 0.14) * 100}% 78%)`);
          root.setProperty('--a-deep', `hsl(${Hue} ${Math.max(0.34, accentS - 0.16) * 100}% 38%)`);
          root.setProperty('--a-glow', `hsla(${Hue}, ${accentS * 100}%, 64%, 0.36)`);
          root.setProperty('--surf0', `hsl(${Hue} 10% 9.5%)`);
          root.setProperty('--surf1', `hsl(${Hue} 10% 13.5%)`);
          root.setProperty('--surf2', `hsl(${Hue} 9% 16.5%)`);
          if (sec) {
            const H2 = sec.i * 30 + 15;
            const s2 = Math.min(0.68, accentS + 0.08);
            root.setProperty('--a2', `hsl(${H2} ${s2 * 100}% 64%)`);
          } else {
            root.setProperty('--a2', 'hsl(40 58% 62%)');
          }
          resolve({ hue: H, sat: accentS });
        } catch (e) {
          resolve(null);
        }
      };
      img.onerror = () => resolve(null);
      img.crossOrigin = 'anonymous';
      img.src = 'assets/wall-' + wall + '.jpg';
    });
  }

  /* ---------------- time helpers ---------------- */

  function frozenDate() {
    const d = new Date();
    if (frozen) {
      const [hh, mm] = frozen.split(':').map(Number);
      d.setHours(hh, mm, 0, 0);
    }
    return d;
  }

  function romanYear(y) {
    const map = [[1000, 'M'], [900, 'CM'], [500, 'D'], [400, 'CD'], [100, 'C'], [90, 'XC'], [50, 'L'], [40, 'XL'], [10, 'X'], [9, 'IX'], [5, 'V'], [4, 'IV'], [1, 'I']];
    let s = '';
    for (const [v, sym] of map) { while (y >= v) { s += sym; y -= v; } }
    return s;
  }

  function isoWeek(d) {
    const t = new Date(Date.UTC(d.getFullYear(), d.getMonth(), d.getDate()));
    const day = t.getUTCDay() || 7;
    t.setUTCDate(t.getUTCDate() + 4 - day);
    const yearStart = new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
    return Math.ceil((((t - yearStart) / 86400000) + 1) / 7);
  }

  /* ---------------- clock geometry ---------------- */

  const NS = 'http://www.w3.org/2000/svg';
  const svg = $('#dial');

  function el(name, attrs) {
    const node = document.createElementNS(NS, name);
    for (const k in attrs) node.setAttribute(k, attrs[k]);
    return node;
  }

  // minute ticks + hour markers
  (function buildTicks() {
    const g = $('#ticks');
    for (let i = 0; i < 60; i++) {
      const a = i * 6 * Math.PI / 180;
      const hour = i % 5 === 0;
      const r1 = hour ? 231 : 241;
      const r2 = hour ? 254 : 251;
      g.appendChild(el('line', {
        x1: 300 + r1 * Math.sin(a), y1: 300 - r1 * Math.cos(a),
        x2: 300 + r2 * Math.sin(a), y2: 300 - r2 * Math.cos(a),
        class: hour ? 'tick-hour' : 'tick-min', 'stroke-linecap': 'round'
      }));
    }
  })();

  // roman numerals
  (function buildNumerals() {
    const g = $('#numerals');
    const labels = ['XII', 'I', 'II', 'III', 'IIII', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI'];
    labels.forEach((lab, i) => {
      const a = i * 30 * Math.PI / 180;
      const r = 208;
      const t = el('text', {
        x: 300 + r * Math.sin(a), y: 300 - r * Math.cos(a),
        class: 'numeral', 'text-anchor': 'middle', 'dominant-baseline': 'central'
      });
      t.textContent = lab;
      g.appendChild(t);
    });
  })();

  // decorative gears
  (function buildGears() {
    const g = $('#gears');
    const specs = [
      { cx: 145, cy: 160, r: 33, thick: 11, dash: '4.6 3.4', spin: 90, op: 0.5 },
      { cx: 456, cy: 175, r: 24, thick: 9, dash: '4.4 3.2', spin: -70, op: 0.45 },
      { cx: 148, cy: 470, r: 20, thick: 8, dash: '4.2 3.2', spin: -110, op: 0.4 }
    ];
    specs.forEach((s, idx) => {
      const grp = el('g', { opacity: s.op, class: idx % 2 === 0 ? 'gear-a' : 'gear-b' });
      grp.style.transformOrigin = `${s.cx}px ${s.cy}px`;
      grp.appendChild(el('circle', { cx: s.cx, cy: s.cy, r: s.r, fill: 'none', stroke: 'url(#brassGrad)', 'stroke-width': s.thick, 'stroke-dasharray': s.dash }));
      grp.appendChild(el('circle', { cx: s.cx, cy: s.cy, r: s.r - s.thick - 1.5, fill: '#171621', stroke: 'rgba(255,255,255,0.09)', 'stroke-width': 1.2 }));
      grp.appendChild(el('circle', { cx: s.cx, cy: s.cy, r: 7, fill: 'none', stroke: 'url(#brassGrad)', 'stroke-width': 2.4 }));
      grp.appendChild(el('circle', { cx: s.cx, cy: s.cy, r: 2.4, fill: 'var(--brass)' }));
      g.appendChild(grp);
    });
  })();

  // moon stars + date window static decor
  (function buildMoonStars() {
    const g = $('#moonStars');
    [[214, 386, 1.1, 0.55], [246, 393, 0.8, 0.7], [222, 416, 0.9, 0.4], [243, 414, 1.25, 0.6], [229, 378, 0.7, 0.5]].forEach(([x, y, r, o]) => {
      g.appendChild(el('circle', { cx: x, cy: y, r, fill: '#f3ecda', opacity: o }));
    });
  })();

  // hands
  function renderHands(now) {
    const hrs = now.getHours() % 12, min = now.getMinutes(), sec = now.getSeconds();
    const hourA = hrs * 30 + min * 0.5 + (frozen ? 0 : sec * 0.008);
    const minA = min * 6 + (frozen ? 0 : sec * 0.1);
    const secA = (frozen ? 0 : sec) * 6;
    $('#hourHand').setAttribute('transform', `rotate(${hourA} 300 300)`);
    $('#minuteHand').setAttribute('transform', `rotate(${minA} 300 300)`);
    $('#secondHand').setAttribute('transform', `rotate(${secA} 300 300)`);
  }

  /* ---------------- moon phase ---------------- */

  const NEW_MOON_EPOCH = Date.UTC(2000, 0, 6, 18, 14, 0);
  const SYNODIC = 29.530588853;

  function moonPhase(now) {
    const age = ((now.getTime() - NEW_MOON_EPOCH) / 86400000) % SYNODIC;
    const frac = ((age % SYNODIC) + SYNODIC) % SYNODIC / SYNODIC;
    const illum = (1 - Math.cos(2 * Math.PI * frac)) / 2;
    let name;
    if (frac < 0.03 || frac > 0.97) name = 'New Moon';
    else if (frac < 0.22) name = 'Waxing Crescent';
    else if (frac < 0.28) name = 'First Quarter';
    else if (frac < 0.47) name = 'Waxing Gibbous';
    else if (frac < 0.53) name = 'Full Moon';
    else if (frac < 0.72) name = 'Waning Gibbous';
    else if (frac < 0.78) name = 'Last Quarter';
    else name = 'Waning Crescent';
    return { frac, illum, name };
  }

  function renderMoon(now) {
    const { frac, illum, name } = moonPhase(now);
    const g = $('#moonPhase');
    g.innerHTML = '';
    // bright disc
    g.appendChild(el('circle', { cx: 230, cy: 402, r: 24.5, fill: 'url(#moonBright)', stroke: 'rgba(240,226,188,0.45)', 'stroke-width': 1 }));
    // shadow disc offset by illumination (dark on the side facing the edge)
    const off = 2 * 24.5 * (1 - illum) * 0.98;
    const waxing = frac < 0.5;
    const darkX = waxing ? 230 - off : 230 + off;
    g.appendChild(el('circle', { cx: darkX, cy: 402, r: 24.5, fill: '#100f16', opacity: 0.96 }));
    // rim light
    g.appendChild(el('circle', { cx: 230, cy: 402, r: 24.5, fill: 'none', stroke: 'rgba(0,0,0,0.35)', 'stroke-width': 1 }));
    $('#plaqueMoon').textContent = name;
    $('#plaqueMoonPct').textContent = `Illumination ${Math.round(illum * 100)}%`;
  }

  /* ---------------- plaques / top bar ---------------- */

  function renderMeta(now) {
    const month = now.toLocaleDateString('en-GB', { month: 'long' });
    const weekday = now.toLocaleDateString('en-GB', { weekday: 'long' });
    const dayNum = now.getDate();
    $('#tbDate').textContent = `${weekday.toUpperCase()} · ${dayNum} ${month.toUpperCase()} · ${romanYear(now.getFullYear())}`;
    $('#plaqueDate').textContent = `${weekday}, ${dayNum} ${month}`;
    $('#plaqueYear').textContent = `${romanYear(now.getFullYear())} · Week ${isoWeek(now)}`;
    $('#dateNumber').textContent = String(dayNum);

    // topbar clock
    const timeStr = now.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false });
    $('#topClock').textContent = timeStr;
    const secEl = $('#topSec');
    if (frozen) {
      secEl.textContent = '';
    } else {
      secEl.textContent = ':' + String(now.getSeconds()).padStart(2, '0');
    }

    // London
    try {
      const utcMs = now.getTime() - now.getTimezoneOffset() * 60000;
      const london = new Intl.DateTimeFormat('en-GB', { timeZone: 'Europe/London', hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(utcMs));
      $('#plaqueCity').textContent = london;
    } catch (e) { /* leave placeholder */ }

    // world times in dashboard
    const cities = [
      ['London', 'Europe/London', 'location_on'],
      ['Tokyo', 'Asia/Tokyo', 'location_on'],
      ['New York', 'America/New_York', 'location_on']
    ];
    const worldEl = $('#worldTimes');
    if (worldEl) {
      const utcMs = now.getTime() - now.getTimezoneOffset() * 60000;
      worldEl.innerHTML = '';
      cities.forEach(([name, tz]) => {
        try {
          const t = new Intl.DateTimeFormat('en-GB', { timeZone: tz, hour: '2-digit', minute: '2-digit', hour12: false }).format(new Date(utcMs));
          const row = document.createElement('div');
          row.className = 'world-row';
          row.innerHTML = `<span class="world-ic"><span class="ic">schedule</span></span><span class="world-city">${name}</span><span class="world-time">${t}</span>`;
          worldEl.appendChild(row);
        } catch (e) { /* skip */ }
      });
    }
  }

  /* ---------------- calendar ---------------- */

  function renderCalendar(now) {
    const y = now.getFullYear(), m = now.getMonth();
    const first = new Date(y, m, 1);
    const startDay = (first.getDay() + 6) % 7; // Monday-first
    const daysInMonth = new Date(y, m + 1, 0).getDate();
    const prevDays = new Date(y, m, 0).getDate();
    const monthName = first.toLocaleDateString('en-GB', { month: 'long', year: 'numeric' });

    const cal = $('#cal');
    cal.innerHTML = `
      <div class="cal-head">
        <span class="cal-month">${monthName}</span>
        <div class="cal-nav">
          <button aria-label="Previous month"><span class="ic">chevron_left</span></button>
          <button aria-label="Next month"><span class="ic">chevron_right</span></button>
        </div>
      </div>
      <div class="cal-week">${['M','T','W','T','F','S','S'].map((d) => `<span>${d}</span>`).join('')}</div>
      <div class="cal-grid"></div>`;

    const grid = cal.querySelector('.cal-grid');
    const today = now.getDate();
    const totalCells = Math.ceil((startDay + daysInMonth) / 7) * 7;
    for (let i = 0; i < totalCells; i++) {
      const dayNum = i - startDay + 1;
      const cell = document.createElement('div');
      cell.className = 'cal-day';
      if (dayNum < 1) {
        cell.classList.add('is-out');
        cell.textContent = prevDays + dayNum;
      } else if (dayNum > daysInMonth) {
        cell.classList.add('is-out');
        cell.textContent = dayNum - daysInMonth;
      } else {
        cell.textContent = dayNum;
        if (dayNum === today) cell.classList.add('is-today');
        if (dayNum === 8 || dayNum === 19 || dayNum === 27) cell.classList.add('has-ev');
      }
      grid.appendChild(cell);
    }
  }

  /* ---------------- gauges ---------------- */

  function buildGauge(gauge) {
    const svgEl = gauge.querySelector('.gauge-svg');
    const frac = parseFloat(gauge.dataset.frac || '0');
    const cx = 50, cy = 44, r = 36;
    const a0 = 135 * Math.PI / 180;
    const sweep = 270 * Math.PI / 180;
    const a1 = a0 + sweep * frac;

    const polar = (deg, rad) => [cx + rad * Math.cos(deg), cy + rad * Math.sin(deg)];
    const arc = (from, to, rad) => {
      const [x1, y1] = polar(from, rad), [x2, y2] = polar(to, rad);
      const large = (to - from) > Math.PI ? 1 : 0;
      return `M ${x1.toFixed(2)} ${y1.toFixed(2)} A ${rad} ${rad} 0 ${large} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
    };

    svgEl.innerHTML = `
      <path d="${arc(a0, a0 + sweep, r)}" fill="none" stroke="rgba(255,255,255,0.09)" stroke-width="7" stroke-linecap="round"/>
      ${frac > 0.02 ? `<path d="${arc(a0, a1, r)}" fill="none" stroke="var(--a)" stroke-width="7" stroke-linecap="round" style="filter: drop-shadow(0 0 5px var(--a-glow))"/>` : ''}
      ${Array.from({ length: 7 }, (_, i) => {
        const t = a0 + sweep * (i / 6);
        const [x1, y1] = polar(t, r + 5.5), [x2, y2] = polar(t, r + 9.5);
        return `<line x1="${x1.toFixed(1)}" y1="${y1.toFixed(1)}" x2="${x2.toFixed(1)}" y2="${y2.toFixed(1)}" stroke="rgba(255,255,255,0.22)" stroke-width="1.4" stroke-linecap="round"/>`;
      }).join('')}
      <line x1="${cx}" y1="${cy}" x2="${(cx + 21 * Math.cos(a1)).toFixed(1)}" y2="${(cy + 21 * Math.sin(a1)).toFixed(1)}" stroke="var(--brass-hi)" stroke-width="2.6" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="4.4" fill="url(#rivets)" stroke="#14101c" stroke-width="1.2"/>
    `;
  }

  /* ---------------- dashboard ---------------- */

  const dash = $('#dash'), dashBackdrop = $('#dashBackdrop'), dashBtn = $('#dashBtn'), dashClose = $('#dashClose');

  function setDash(open) {
    dash.classList.toggle('is-open', open);
    dashBackdrop.classList.toggle('is-open', open);
    dashBtn.classList.toggle('is-open', open);
    dash.setAttribute('aria-hidden', String(!open));
  }
  dashBtn.addEventListener('click', () => setDash(!dash.classList.contains('is-open')));
  dashClose.addEventListener('click', () => setDash(false));
  dashBackdrop.addEventListener('click', () => setDash(false));
  document.addEventListener('keydown', (e) => { if (e.key === 'Escape') setDash(false); });

  // workspace navigation
  const wsButtons = $$('.ws');
  const dashTitle = $('#dash .dash-title');
  wsButtons.forEach((btn) => btn.addEventListener('click', () => {
    wsButtons.forEach((b) => b.classList.remove('is-active'));
    btn.classList.add('is-active');
    dashTitle.textContent = 'Workspace ' + ['I', 'II', 'III', 'IV', 'V'][Number(btn.dataset.ws) - 1];
  }));

  // media toggle
  const playBtn = $('.mc-play .ic');
  let playing = true;
  $('.mc-play').addEventListener('click', () => {
    playing = !playing;
    playBtn.textContent = playing ? 'pause' : 'play_arrow';
  });

  // clear notifications (demo)
  const clearBtn = $('.sec-clear');
  if (clearBtn) clearBtn.addEventListener('click', () => $('.notif-list').classList.toggle('is-empty'));

  /* ---------------- main loop ---------------- */

  function renderAll() {
    const now = frozenDate();
    renderHands(now);
    renderMoon(now);
    renderMeta(now);
    renderCalendar(now);
  }

  function buildSvg() {
    // clock defs used by gauges
    const defs = el('defs');
    const rivet = el('radialGradient', { id: 'rivets', cx: '0.35', cy: '0.3', r: '0.95' });
    ['0|#f6e3ae', '0.55|#caa25e', '1|#5e4420'].forEach(([o, c]) => {
      rivet.appendChild(el('stop', { offset: o, 'stop-color': c }));
    });
    defs.appendChild(rivet);
    const moonBright = el('radialGradient', { id: 'moonBright', cx: '0.42', cy: '0.38', r: '0.78' });
    ['0|#fbf3dd', '0.55|#e4d7b4', '1|#b3a276'].forEach(([o, c]) => {
      moonBright.appendChild(el('stop', { offset: o, 'stop-color': c }));
    });
    defs.appendChild(moonBright);
    svg.insertBefore(defs, svg.firstChild);

    $$('.gauge').forEach(buildGauge);
  }

  buildSvg();
  renderAll();
  applyPalette().then(() => {
    // re-render gauges so accent vars resolve after paint
    $$('.gauge').forEach(buildGauge);
  });

  if (frozen) {
    setTimeout(renderAll, 100); // cheap re-render after fonts/images settle
  } else {
    setInterval(renderAll, 1000);
  }
})();
