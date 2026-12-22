#!/usr/bin/env python3
"""Generate a hand-cartography-style contour map SVG (ink on transparent)."""
import math
import random

random.seed(11)

def ring_path(cx, cy, R, squash=0.72, n=140, wob=1.0, widen=1.30):
    phases = [random.uniform(0, 2 * math.pi) for _ in range(3)]
    amps = [0.10 * wob, 0.15 * wob, 0.06 * wob]
    freq = [2, 3, 6]
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        r = R * (1 + sum(a * math.sin(f * t + p) for a, p, f in zip(amps, phases, freq)))
        x = cx + r * math.cos(t) * widen
        y = cy + r * math.sin(t) * squash
        pts.append((x, y))
    out = [f"M {pts[0][0]:.1f} {pts[0][1]:.1f}"]
    for i in range(n):
        p0 = pts[(i - 1) % n]; p1 = pts[i]; p2 = pts[(i + 1) % n]; p3 = pts[(i + 2) % n]
        c1x = p1[0] + (p2[0] - p0[0]) / 6.0
        c1y = p1[1] + (p2[1] - p0[1]) / 6.0
        c2x = p2[0] - (p3[0] - p1[0]) / 6.0
        c2y = p2[1] - (p3[1] - p1[1]) / 6.0
        out.append(f"C {c1x:.1f} {c1y:.1f} {c2x:.1f} {c2y:.1f} {p2[0]:.1f} {p2[1]:.1f}")
    out.append("Z")
    return " ".join(out)

def hill(cx, cy, base_r, step, count, start=1.0, alpha=0.9, width=2.5, wob=1.0):
    paths = []
    for i in range(count):
        R = base_r + step * i + 26  # keep small rings generous
        if i == 0:
            R2 = R
            paths.append(
                f'<path d="{ring_path(cx, cy, R2, wob=wob)}" fill="none" stroke="#8a6238" '
                f'stroke-width="{width}" stroke-opacity="{alpha}" stroke-linejoin="round"/>'
            )
            continue
        paths.append(
            f'<path d="{ring_path(cx, cy, R, wob=wob)}" fill="none" stroke="#8a6238" '
            f'stroke-width="{width}" stroke-opacity="{alpha}" stroke-linejoin="round"/>'
        )
    return "\n    ".join(paths)

def label(x, y, text, size=17, anchor="middle", rot=0, opacity=0.85):
    return (f'<text x="{x}" y="{y}" text-anchor="{anchor}" transform="rotate({rot} {x} {y})" '
            f'font-family="Cormorant Garamond, serif" font-style="italic" font-size="{size}" '
            f'fill="#5c4630" fill-opacity="{opacity}" letter-spacing="1.5">{text}</text>')

# ---- compose the plate -------------------------------------------------
H = []  # hill 1: the steep climb
H.append(hill(262, 330, 34, 40, 7, wob=1.0))
# hill 2: the fog
H.append(hill(548, 428, 30, 34, 5, wob=1.15))
# little ridge, bottom left
H.append(hill(140, 505, 22, 26, 3, wob=0.9))

blob_paths = "\n    ".join(H)

# dashed route from lower-left corner to upper-right
route = ('M 96 600 C 200 560, 260 520, 330 470 C 420 410, 460 340, 560 250 '
         'C 610 210, 650 160, 700 108')
# small harbour ring at the end of the route
harbour = ('<circle cx="700" cy="108" r="9" fill="none" stroke="#8f3a26" stroke-width="2.4"/>'
           '<circle cx="700" cy="108" r="2.6" fill="#8f3a26"/>')
# marker: where the page begins (a small x-mark)
marker = ('<path d="M 96 592 l 14 14 M 110 592 l -14 14" stroke="#8f3a26" stroke-width="2.6" stroke-linecap="round"/>')

# winding river
river = ('M 780 40 C 680 110, 640 160, 620 230 C 600 300, 660 340, 700 400 '
         'C 735 452, 790 480, 830 560')

compass = f'''<g transform="translate(688 138)" stroke="#4e3a24" stroke-opacity="0.85" fill="none">
    <circle r="26" stroke-width="1.6"/>
    <circle r="20.5" stroke-width="0.8"/>
    <path d="M 0 -18 L 5.5 8 L 0 3.4 L -5.5 8 Z" fill="#8f3a26" stroke="none"/>
    <path d="M 0 18 L 4 4 L -4 4 Z" fill="#5c4630" stroke="none"/>
    <text y="-31" x="0" text-anchor="middle" font-family="Cinzel, serif" font-size="12" fill="#5c4630" stroke="none" letter-spacing="1">N</text>
  </g>'''

# scale bar
scalebar = '''<g transform="translate(64 664)" stroke="#5c4630" stroke-opacity="0.85">
  <path d="M 0 0 h 88" stroke-width="1.6"/>
  <path d="M 0 -4 v 8 M 44 -4 v 8 M 88 -4 v 8" stroke-width="1.6"/>
  <text x="44" y="20" text-anchor="middle" font-family="Cinzel, serif" font-size="9" letter-spacing="2" fill="#5c4630" stroke="none">HOURS</text>
</g>'''

# coordinate ticks along the plate edge
ticks = []
for i in range(1, 12):
    x = 60 + i * 60
    ticks.append(f'<line x1="{x}" y1="24" x2="{x}" y2="31" stroke="#5c4630" stroke-opacity="0.55" stroke-width="1.4"/>')
    ticks.append(f'<line x1="{x}" y1="705" x2="{x}" y2="698" stroke="#5c4630" stroke-opacity="0.55" stroke-width="1.4"/>')
for j in range(1, 7):
    y = 60 + j * 96
    ticks.append(f'<line x1="24" y1="{y}" x2="31" y2="{y}" stroke="#5c4630" stroke-opacity="0.55" stroke-width="1.4"/>')
    ticks.append(f'<line x1="773" y1="{y}" x2="766" y2="{y}" stroke="#5c4630" stroke-opacity="0.55" stroke-width="1.4"/>')
ticks = "\n    ".join(ticks)

svg = f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 730" role="img" aria-label="A hand-drawn contour map of a landscape: two peaks, a dashed route, a river and a compass rose">
  <style>
@font-face{{font-family:'Cormorant Garamond';src:url('fonts/CormorantGaramond-Italic.ttf') format('truetype');font-weight:300 700;font-style:italic}}
@font-face{{font-family:'Cinzel';src:url('fonts/Cinzel.ttf') format('truetype');font-weight:400 900}}
  </style>
  <rect x="10" y="10" width="780" height="710" fill="none" stroke="#4a3a26" stroke-width="2.6"/>
  <rect x="22" y="22" width="756" height="686" fill="none" stroke="#4a3a26" stroke-width="1.1"/>
  {ticks}
  {blob_paths}
    <path d="{river}" fill="none" stroke="#3f5f63" stroke-width="4.6" stroke-opacity="0.85" stroke-linecap="round"/>
    <path d="{river}" fill="none" stroke="#3f5f63" stroke-width="1.4" stroke-opacity="0.95" stroke-linecap="round" stroke-dasharray="0.1 9"/>
  <path d="{route}" fill="none" stroke="#8f3a26" stroke-width="3.1" stroke-opacity="0.9" stroke-linecap="round" stroke-dasharray="1 11"/>
  {marker}
  {harbour}
  {compass}
  {scalebar}
  {label(262, 180, "the steep climb", 22, rot=-7)}
  {label(548, 505, "the fog", 22, rot=4)}
  {label(706, 86, "safe harbour", 18, anchor="end", rot=-12)}
  {label(148, 588, "your footing", 15, rot=-9)}
  {label(742, 610, "the river&#8217;s low", 14, rot=-58)}
  {label(48, 62, "field notes · interior survey", 13, anchor="start", opacity=0.6)}
</svg>'''

with open("/work/assets/map.svg", "w") as f:
    f.write(svg)
print("written", len(svg), "chars")
