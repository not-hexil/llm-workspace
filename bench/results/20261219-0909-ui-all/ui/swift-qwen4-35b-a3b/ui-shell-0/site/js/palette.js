/* ═══════════════════════════════════════════════════════════════
   Wallpaper-reactive palette.
   Nothing here is hard-coded per wallpaper: the whole scheme is
   derived from the wallpaper's own pixels (canvas sample).
   ═══════════════════════════════════════════════════════════════ */
(function () {
  'use strict';

  const HUE_BRASS = 38;               // the steampunk material stays brass on any wallpaper
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const dist = (a, b) => { const d = Math.abs(a - b) % 360; return d > 180 ? 360 - d : d; };

  function rgbToHsl(r, g, b) {
    r /= 255; g /= 255; b /= 255;
    const max = Math.max(r, g, b), min = Math.min(r, g, b), l = (max + min) / 2, d = max - min;
    let h = 0, s = 0;
    if (d) {
      s = l > .5 ? d / (2 - max - min) : d / (max + min);
      h = max === r ? (g - b) / d + (g < b ? 6 : 0) : max === g ? (b - r) / d + 2 : (r - g) / d + 4;
      h *= 60;
    }
    return [h, s, l];
  }

  /* Sample the wallpaper into a hue histogram + a mean luminance. */
  function analyse(img) {
    const W = 128, H = Math.round(W * (img.naturalHeight / img.naturalWidth));
    const cv = document.createElement('canvas'); cv.width = W; cv.height = H;
    const cx = cv.getContext('2d', { willReadFrequently: true });
    cx.drawImage(img, 0, 0, W, H);
    const data = cx.getImageData(0, 0, W, H).data;

    const BINS = 72;                                  // 5° buckets
    const hist = new Float64Array(BINS);
    let lum = 0, satSum = 0, n = 0;

    for (let i = 0; i < data.length; i += 4) {
      const r = data[i], g = data[i + 1], b = data[i + 2];
      const [h, s, l] = rgbToHsl(r, g, b);
      lum += l; satSum += s; n++;
      if (s < .12) continue;                          // greys carry no chroma
      // favour vivid, mid-to-light pixels (what the eye reads as "the colour")
      const w = Math.pow(s, 1.15) * (.28 + l) * (1 - Math.max(0, l - .93) * 6);
      hist[Math.floor(h / 360 * BINS) % BINS] += w;
    }

    // circular smoothing (3 passes) so noise cannot win
    const sm = new Float64Array(BINS);
    for (let pass = 0; pass < 3; pass++) {
      for (let i = 0; i < BINS; i++) {
        sm[i] = (hist[(i - 1 + BINS) % BINS] + hist[i] * 1.6 + hist[(i + 1) % BINS]) / 3.6;
      }
      hist.set(sm);
    }

    let primary = 0, pw = -1;
    for (let i = 0; i < BINS; i++) if (hist[i] > pw) { pw = hist[i]; primary = i; }

    // secondary: the strongest hue well away from the primary
    let secondary = (primary + 24) % BINS, sw = -1;
    for (let i = 0; i < BINS; i++) {
      if (dist(i * 5, primary * 5) < 55) continue;
      if (hist[i] > sw) { sw = hist[i]; secondary = i; }
    }

    return {
      hueA: primary * 5,
      hueB: secondary * 5,
      meanL: lum / n,
      meanS: satSum / n
    };
  }

  function hsl(h, s, l) {
    return `hsl(${((h % 360) + 360) % 360} ${clamp(s, 0, 100).toFixed(1)}% ${clamp(l, 0, 100).toFixed(1)}%)`;
  }

  function apply(m) {
    const r = document.documentElement.style;
    const set = (k, v) => r.setProperty(k, v);

    // accent = the wallpaper's own dominant colour (never swapped out),
    // with a minority hue as the supporting one
    const hueA = m.hueA;
    const hueB = m.hueB;

    const accentS = clamp(46 + m.meanS * 52, 52, 82);
    const accentL = clamp(60 + m.meanL * 12, 60, 74);

    // surfaces stay dark whatever the wallpaper: the shell is dark-locked
    const surHue = m.hueA, surS = clamp(6 + m.meanS * 16, 7, 20);
    const lift = clamp(m.meanL * 10, 0, 6);

    set('--accent', hsl(hueA, accentS, accentL));
    set('--accent-2', hsl(hueB, clamp(accentS - 6, 40, 78), clamp(accentL - 6, 54, 70)));
    set('--accent-ink', hsl(hueA, clamp(accentS - 10, 40, 70), 11));

    set('--s-0', hsl(surHue, surS, 6.5 + lift * .5));
    set('--s-1', hsl(surHue, surS, 9.5 + lift * .6));
    set('--s-2', hsl(surHue, surS * .95, 12.5 + lift * .7));
    set('--s-3', hsl(surHue, surS * .9, 16.5 + lift * .8));

    set('--face-1', hsl(surHue, surS * .8, 13 + lift * .5));
    set('--face-2', hsl(surHue, surS * .7, 9.5 + lift * .4));
    set('--face-3', hsl(surHue, surS * .6, 5.5 + lift * .3));

    set('--text', hsl(hueA, 14, 95));
    set('--dim', hsl(hueA, 12, 71));
    set('--faint', hsl(hueA, 9, 52));
    // a translucent hairline built from the same hue
    set('--line', `hsl(${hueA} 14% 72% / .085)`);

    // dark-lock: brighter wallpaper ⇒ heavier scrim
    set('--scrim', clamp(.34 + m.meanL * .62, .40, .70).toFixed(3));

    // brass is the shell's constant material; when the wallpaper is itself
    // warm it is pushed cooler/brighter so the two never muddy together
    const warm = dist(hueA, HUE_BRASS) < 24;
    const bH = warm ? HUE_BRASS + 12 : HUE_BRASS;
    set('--brass-hi', hsl(bH, warm ? 70 : 62, warm ? 84 : 82));
    set('--brass', hsl(bH, warm ? 52 : 46, warm ? 60 : 58));
    set('--brass-dk', hsl(bH - 2, 44, warm ? 32 : 30));
  }

  window.HorologiumPalette = {
    load(url) {
      const img = new Image();
      img.src = url;
      return new Promise(resolve => {
        const done = () => { try { apply(analyse(img)); } catch (e) { /* keep defaults */ } resolve(); };
        if (img.complete && img.naturalWidth) done();
        else { img.onload = done; img.onerror = done; }
      });
    },
    analyse: analyse
  };
})();