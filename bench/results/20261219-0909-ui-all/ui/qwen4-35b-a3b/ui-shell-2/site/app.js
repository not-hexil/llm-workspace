/* ================= Horologium — shell logic =================
   - wallpaper-reactive accent palette (canvas sampling, never hard-coded)
   - dark-locked clay theme
   - horological clock with complications: moon phase, date, world time, digital aperture
*/
(function () {
  'use strict';

  var q = new URLSearchParams(location.search);
  var wall = ['1', '2', '3'].indexOf(q.get('wall')) >= 0 ? q.get('wall') : '1';
  var wallURL = 'assets/wall-' + wall + '.jpg';
  document.getElementById('wallpaper').style.setProperty('--wallurl', 'url("' + wallURL + '")');

  var frozen = null;
  var tm = q.get('time');
  if (tm && /^\d{1,2}:\d{2}$/.test(tm)) {
    var p = tm.split(':');
    var hh = Math.min(23, parseInt(p[0], 10)), mm = Math.min(59, parseInt(p[1], 10));
    frozen = new Date(); frozen.setHours(hh, mm, 0, 0);
  }
  function now() { return frozen || new Date(); }
  function pad(n) { return (n < 10 ? '0' : '') + n; }

  /* ---------------- wallpaper-reactive palette ---------------- */
  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    var mx = Math.max(r, g, b), mn = Math.min(r, g, b);
    var h = 0, s = 0, l = (mx + mn) / 2, d = mx - mn;
    if (d) {
      s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
      if (mx === r) h = (g - b) / d + (g < b ? 6 : 0);
      else if (mx === g) h = (b - r) / d + 2;
      else h = (r - g) / d + 4;
      h *= 60;
    }
    return [h, s, l];
  }

  function derivePalette(img) {
    var W = 120, H = 68;
    var c = document.createElement('canvas'); c.width = W; c.height = H;
    var ctx = c.getContext('2d', { willReadFrequently: true });
    ctx.drawImage(img, 0, 0, W, H);
    var data;
    try { data = ctx.getImageData(0, 0, W, H).data; } catch (e) { return fallbackPalette(); }

    var bins = new Array(36).fill(0);
    var sumL = 0, n = 0;
    for (var i = 0; i < data.length; i += 4) {
      var r = data[i], g = data[i + 1], b = data[i + 2];
      var hsl = rgbToHsl(r, g, b);
      sumL += hsl[2]; n++;
      if (hsl[1] > 0.30 && hsl[2] > 0.10 && hsl[2] < 0.92) {
        var w = hsl[1] * (1 - Math.abs(hsl[2] - 0.5) * 1.2);
        bins[Math.floor(hsl[0] / 10) % 36] += w;
      }
    }
    var avgL = sumL / Math.max(1, n);

    // dominant hue (weighted circular refinement around the peak bin)
    var peak = 0;
    for (var bI = 1; bI < 36; bI++) if (bins[bI] > bins[peak]) peak = bI;
    var total = 0;
    for (bI = 0; bI < 36; bI++) total += bins[bI];

    var hue = peak * 10 + 5;
    if (total > 0) {
      var sx = 0, sy = 0, sw = 0;
      for (var k = -2; k <= 2; k++) {
        var idx = (peak + k + 36) % 36;
        var rad = (peak * 10 + 5 + k * 10) * Math.PI / 180;
        sx += Math.cos(rad) * bins[idx]; sy += Math.sin(rad) * bins[idx]; sw += bins[idx];
      }
      if (sw > 0) hue = (Math.atan2(sy, sx) * 180 / Math.PI + 360) % 360;
    }

    // secondary: strongest hue at least 90° away (split-complement, for cohesion)
    var hue2 = (hue + 180) % 360, best2 = -1;
    for (bI = 0; bI < 36; bI++) {
      var h2 = bI * 10 + 5;
      var dist = Math.min(Math.abs(h2 - hue), 360 - Math.abs(h2 - hue));
      if (dist >= 90 && dist <= 210 && bins[bI] > best2) { best2 = bins[bI]; hue2 = h2; }
    }
    if (best2 <= 0) hue2 = (hue + 150) % 360;

    applyPalette(hue, hue2, avgL);
  }

  function fallbackPalette() { applyPalette(38, 190, 0.3); }

  function applyPalette(hue, hue2, avgL) {
    var rs = document.documentElement.style;
    var sat = 72;
    rs.setProperty('--accent', 'hsl(' + hue.toFixed(1) + ' ' + sat + '% 62%)');
    rs.setProperty('--accent-2', 'hsl(' + hue2.toFixed(1) + ' 58% 58%)');
    rs.setProperty('--accent-soft', 'hsla(' + hue.toFixed(1) + ',' + sat + '%,60%,.30)');
    rs.setProperty('--accent-glow', 'hsla(' + hue.toFixed(1) + ',' + sat + '%,60%,.16)');
    rs.setProperty('--accent-deep', 'hsl(' + hue.toFixed(1) + ' ' + sat + '% 34%)');
    // panel tint: dark clay nudged toward the wallpaper hue (dark-locked)
    rs.setProperty('--panel-tint', 'hsla(' + hue.toFixed(1) + ',18%,9%,.88)');
    // scrim: strengthen over bright wallpapers so the dark shell stays legible
    var scrim = 0.24 + Math.max(0, Math.min(0.26, (avgL - 0.28) * 0.55));
    rs.setProperty('--scrim', scrim.toFixed(3));
  }

  var img = new Image();
  img.onload = function () { derivePalette(img); };
  img.onerror = fallbackPalette;
  img.src = wallURL;

  /* ---------------- build the dial ---------------- */
  var SVGNS = 'http://www.w3.org/2000/svg';
  function el(name, attrs, parent) {
    var e = document.createElementNS(SVGNS, name);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }

  // ticks
  var ticks = document.getElementById('ticks');
  for (var i = 0; i < 60; i++) {
    var a = i * 6 * Math.PI / 180;
    var isHour = i % 5 === 0;
    var r1 = isHour ? 184 : 193, r2 = 200;
    var ln = el('line', {
      x1: 240 + r1 * Math.sin(a), y1: 240 - r1 * Math.cos(a),
      x2: 240 + r2 * Math.sin(a), y2: 240 - r2 * Math.cos(a),
      'class': i === 0 ? 'tick-accent' : (isHour ? 'tick-hour' : 'tick-min')
    }, ticks);
  }

  // roman numerals (clock convention: IIII)
  var numerals = ['XII', 'I', 'II', 'IIII', 'V', 'VI', 'VII', 'VIII', 'IX', 'X', 'XI'];
  var numG = document.getElementById('numerals');
  for (i = 0; i < 12; i++) {
    a = i * 30 * Math.PI / 180;
    var t = el('text', {
      x: 240 + 163 * Math.sin(a), y: 240 - 163 * Math.cos(a),
      'text-anchor': 'middle', 'dominant-baseline': 'central',
      'class': i === 0 ? 'numeral numeral-go' : 'numeral'
    }, numG);
    t.textContent = numerals[i];
  }

  // month in blackletter, above centre
  document.getElementById('month-text').textContent = monthName(now().getMonth(), true);

  // rivets around the case
  var rivets = document.getElementById('rivets');
  for (i = 0; i < 8; i++) {
    a = (i * 45 + 22.5) * Math.PI / 180;
    el('circle', { cx: 240 + 216 * Math.sin(a), cy: 240 - 216 * Math.cos(a), r: 5, 'class': 'rivet' }, rivets);
  }

  // gears peeking from behind the case
  function makeGear(cx, cy, r, teeth, spinClass) {
    var outer = el('g', {}, document.getElementById('gears'));
    var g = el('g', { 'class': spinClass }, outer);
    for (var ti = 0; ti < teeth; ti++) {
      var ta = ti * 360 / teeth;
      el('rect', {
        x: cx - r * 0.14, y: cy - r - r * 0.18, width: r * 0.28, height: r * 0.34, rx: 2,
        'class': 'gear-tooth', transform: 'rotate(' + ta + ' ' + cx + ' ' + cy + ')'
      }, g);
    }
    el('circle', { cx: cx, cy: cy, r: r, 'class': 'gear-body' }, g);
    el('circle', { cx: cx, cy: cy, r: r * 0.34, 'class': 'gear-hole' }, g);
    for (ti = 0; ti < 4; ti++) {
      ta = ti * 90 + 45;
      var hr = r * 0.62 * Math.PI / 180;
      el('circle', {
        cx: cx + r * 0.62 * Math.sin(ta * Math.PI / 180), cy: cy - r * 0.62 * Math.cos(ta * Math.PI / 180),
        r: r * 0.13, 'class': 'gear-hole'
      }, g);
    }
  }
  makeGear(103, 103, 62, 12, 'spin-slow');
  makeGear(390, 374, 76, 14, 'spin-rev');
  makeGear(398, 96, 36, 9, 'spin-rev');
  makeGear(88, 390, 42, 10, 'spin-slow');

  // world-time city labels
  var wc = document.getElementById('world-cities');
  var cities = [['LON', 240, 321], ['TYO', 262, 342], ['NYC', 240, 361], ['PAR', 218, 342]];
  cities.forEach(function (c) {
    var t = el('text', { x: c[1], y: c[2], 'text-anchor': 'middle', 'dominant-baseline': 'central', 'class': 'city-label' }, wc);
    t.textContent = c[0];
  });

  /* ---------------- calendar ---------------- */
  var DOW = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
  function monthName(m, archaic) {
    var names = ['January', 'February', 'March', 'April', 'May', 'June',
      'July', 'August', 'September', 'October', 'November', 'December'];
    if (!archaic) return names[m];
    return ['Januarius', 'Februarius', 'Martius', 'Aprilis', 'Maius', 'Junius',
      'Iulius', 'Augustus', 'September', 'October', 'November', 'December'][m];
  }
  function romanYear(y) {
    var map = [[1000, 'M'], [900, 'CM'], [500, 'D'], [400, 'CD'], [100, 'C'], [90, 'XC'],
      [50, 'L'], [40, 'XL'], [10, 'X'], [9, 'IX'], [5, 'V'], [4, 'IV'], [1, 'I']];
    var s = '';
    map.forEach(function (m) { while (y >= m[0]) { s += m[1]; y -= m[0]; } });
    return s;
  }

  function buildCalendar(d) {
    var grid = document.getElementById('cal-grid');
    document.getElementById('cal-month').textContent = monthName(d.getMonth()) + ' ' + d.getFullYear();
    DOW.forEach(function (w) {
      var e = document.createElement('div'); e.className = 'cal-dow'; e.textContent = w; grid.appendChild(e);
    });
    var first = new Date(d.getFullYear(), d.getMonth(), 1);
    var days = new Date(d.getFullYear(), d.getMonth() + 1, 0).getDate();
    var prevDays = new Date(d.getFullYear(), d.getMonth(), 0).getDate();
    var startDow = first.getDay();
    for (var i = 0; i < startDow; i++) {
      var e2 = document.createElement('div');
      e2.className = 'cal-day dim'; e2.textContent = prevDays - startDow + i + 1; grid.appendChild(e2);
    }
    for (var day = 1; day <= days; day++) {
      var e3 = document.createElement('div');
      var isToday = day === d.getDate() && d.getMonth() === now().getMonth();
      e3.className = 'cal-day' + (isToday ? ' today' : '');
      e3.textContent = day;
      grid.appendChild(e3);
    }
  }

  /* ---------------- gauges ---------------- */
  var CIRC = 2 * Math.PI * 32; // r = 32
  function setGauge(arcId, valId, pct, label) {
    var arc = document.getElementById(arcId);
    arc.style.strokeDashoffset = (CIRC * (1 - pct / 100)).toFixed(2);
    if (label !== undefined) document.getElementById(valId).textContent = label;
  }

  /* ---------------- clock rendering ---------------- */
  function moonPhase(d) {
    var synodic = 29.53058867;
    var newMoon = Date.UTC(2000, 0, 6, 18, 14);
    var days = (d.getTime() - newMoon) / 86400000;
    return (((days % synodic) + synodic) % synodic) / synodic;
  }

  var MONTHS = ['January', 'February', 'March', 'April', 'May', 'June',
    'July', 'August', 'September', 'October', 'November', 'December'];
  var DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];

  function renderClock() {
    var d = now();
    var h = d.getHours(), m = d.getMinutes(), s = d.getSeconds();

    var hA = ((h % 12) + m / 60) * 30;
    var mA = (m + s / 60) * 6;
    var sA = s * 6;
    document.getElementById('hand-hour').style.transform = 'rotate(' + hA + 'deg)';
    document.getElementById('hand-min').style.transform = 'rotate(' + mA + 'deg)';
    document.getElementById('hand-sec').style.transform = 'rotate(' + sA + 'deg)';

    // complications
    document.getElementById('date-text').textContent = pad(d.getDate());
    document.getElementById('digital-text').textContent = pad(h) + ':' + pad(m);

    var ph = moonPhase(d);
    var dx = 26 * (1 - Math.cos(2 * Math.PI * ph)) * (ph < 0.5 ? -1 : 1);
    document.getElementById('moon-shadow').setAttribute('transform', 'translate(' + dx.toFixed(2) + ',0)');

    // caption
    document.getElementById('caption-date').textContent =
      DAYS[d.getDay()] + ' · ' + d.getDate() + ' ' + MONTHS[d.getMonth()];
    document.getElementById('caption-sub').textContent =
      'Anno Domini ' + romanYear(d.getFullYear()) + ' · the horologium keeps perfect time';

    buildCalendar(d);
  }

  renderClock();
  setGauge('g-cpu', 'v-cpu', 34);
  setGauge('g-ram', 'v-ram', 57);
  setGauge('g-temp', 'v-temp', 46, '46°');

  if (!frozen) {
    setInterval(function () { renderClock(); }, 1000);
    document.getElementById('media-progress').style.width = '48%';
  }
})();