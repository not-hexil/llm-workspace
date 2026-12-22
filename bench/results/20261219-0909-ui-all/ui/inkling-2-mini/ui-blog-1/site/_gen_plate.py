#!/usr/bin/env python3
"""Generate the 'survey plate' cartographic artwork (assets/survey-plate.svg)."""
import math

INK = "#2b2620"
RUST = "#a14d2a"
PINE = "#3d5a4c"

def pt(r, theta, cx, cy, squash, a1, f1, p1, a2, f2, p2):
    rr = r * (1 + a1 * math.sin(f1 * theta + p1) + a2 * math.sin(f2 * theta + p2))
    return cx + rr * math.cos(theta), cy + rr * squash * math.sin(theta)

def contour_path(cx, cy, base, squash, a1, f1, p1, a2, f2, p2, n=160):
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        x, y = pt(base, t, cx, cy, squash, a1, f1, p1, a2, f2, p2)
        pts.append((x, y))
    d = f"M {pts[0][0]:.1f} {pts[0][1]:.1f} "
    for x, y in pts[1:]:
        d += f"L {x:.1f} {y:.1f} "
    return d + "Z"

W, H = 640, 780
parts = []

# ---- grid (faint) ----
grid = "<g stroke='%s' stroke-width='1' opacity='0.13'>" % INK
for x in range(40, W, 60):
    grid += f"<line x1='{x}' y1='18' x2='{x}' y2='{H-18}' stroke-dasharray='1 4'/>"
for y in range(40, H, 60):
    grid += f"<line x1='18' y1='{y}' x2='{W-18}' y2='{y}' stroke-dasharray='1 4'/>"
grid += "</g>"
parts.append(grid)

# ---- neatline frame ----
neat = f"""<g fill='none' stroke='{INK}'>
<rect x='18' y='18' width='{W-36}' height='{H-36}' stroke-width='2.6'/>
<rect x='26' y='26' width='{W-52}' height='{H-52}' stroke-width='0.9' opacity='0.75'/>
</g>"""
parts.append(neat)

# ---- edge ticks ----
ticks = []
for x in range(40, W-20, 60):
    ticks.append(f"<line x1='{x}' y1='18' x2='{x}' y2='28' stroke='{INK}' stroke-width='1.6'/>")
    ticks.append(f"<line x1='{x}' y1='{H-28}' x2='{x}' y2='{H-18}' stroke='{INK}' stroke-width='1.6'/>")
for y in range(40, H-20, 60):
    ticks.append(f"<line x1='18' y1='{y}' x2='28' y2='{y}' stroke='{INK}' stroke-width='1.6'/>")
    ticks.append(f"<line x1='{W-28}' y1='{y}' x2='{W-18}' y2='{y}' stroke='{INK}' stroke-width='1.6'/>")
parts.append("<g>" + "".join(ticks) + "</g>")

# ---- contours ----
CX, CY = 300, 380
contours = []
LEVELS = 9
ELEV = 220
for k in range(LEVELS):
    f1 = 2 + (k % 3)
    f2 = 5 + (k % 4)
    p1 = k * 1.9 + 0.4
    p2 = k * 2.7 + 1.1
    a1 = 0.05 + k * 0.022
    a2 = 0.04 + k * 0.012
    base = 42 + k * 21
    squash = 0.76 + 0.05 * math.sin(k * 0.8)
    is_ridge = (k == 5)
    stroke = RUST if is_ridge else INK
    width = 2.5 if is_ridge else (1.9 if k % 3 == 2 else 1.3)
    opacity = 1.0 if is_ridge else (0.9 if k % 3 == 2 else 0.62)
    d = contour_path(CX, CY, base, squash, a1, f1, p1, a2, f2, p2)
    fill_a = max(0.03, 0.115 - k * 0.0095)
    fill = f'rgba(43,38,32,{fill_a:.3f})' if not is_ridge else 'rgba(161,77,42,0.12)'
    contours.append(f"<path d='{d}' fill='{fill}' stroke='{stroke}' stroke-width='{width}' opacity='{opacity}'/>")
    # elevation label on the left side, on index contours
    if k % 3 == 2:
        elev = ELEV + k * 40
        x, y = pt(base, math.pi + 0.12, CX, CY, squash, a1, f1, p1, a2, f2, p2)
        contours.append(f"<text x='{x+14:.0f}' y='{y:.0f}' font-family='JetBrainsMono Nerd Font, monospace' font-size='13' fill='{INK}' opacity='0.9' letter-spacing='1' text-anchor='start'>{elev}</text>")
parts.append("<g>" + "".join(contours) + "</g>")

# ---- peak marker (rust triangle at the summit) ----
parts.append(f"""<g>
<path d='M 316 356 L 326 376 L 306 376 Z' fill='{RUST}'/>
<text x='316' y='396' font-family='JetBrainsMono Nerd Font, monospace' font-size='12' fill='{INK}' text-anchor='middle' letter-spacing='1'>540</text>
</g>""")

# ---- constellation (upper right) ----
stars = [(452, 108), (497, 82), (536, 118), (521, 168), (462, 152), (408, 132)]
lines = [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (2, 4)]
cl = [f"<line x1='{stars[a][0]}' y1='{stars[a][1]}' x2='{stars[b][0]}' y2='{stars[b][1]}' stroke='{PINE}' stroke-width='1.2' stroke-dasharray='2 5' opacity='1.0'/>" for a, b in lines]
cl += [f"<circle cx='{x}' cy='{y}' r='{3.4 if i % 2 == 0 else 2.5}' fill='{INK}'/>" for i, (x, y) in enumerate(stars)]
# one sparkle
cl.append(f"<g stroke='{PINE}' stroke-width='1.2' opacity='0.95'><line x1='497' y1='66' x2='497' y2='98'/><line x1='482' y1='82' x2='512' y2='82'/></g>")
parts.append("<g>" + "".join(cl) + "</g>")

# ---- route (bottom left -> center) ----
route = "M 60 692 C 140 668, 165 610, 215 600 C 280 588, 268 500, 298 458"
parts.append(f"<path d='{route}' fill='none' stroke='{RUST}' stroke-width='2.4' stroke-dasharray='1 9' stroke-linecap='round'/>")
# start dot + HOME tag
parts.append(f"<circle cx='60' cy='692' r='5' fill='none' stroke='{RUST}' stroke-width='1.6'/><circle cx='60' cy='692' r='1.8' fill='{RUST}'/>")
parts.append(f"<text x='74' y='697' font-family='JetBrainsMono Nerd Font, monospace' font-size='9' fill='{RUST}' letter-spacing='2'>HOME</text>")
# flag at end
parts.append(f"""<g>
<line x1='298' y1='458' x2='298' y2='420' stroke='{RUST}' stroke-width='1.8'/>
<path d='M 298 420 L 330 430 L 298 440 Z' fill='{RUST}'/>
<circle cx='298' cy='458' r='3.4' fill='{INK}'/>
</g>""")

# ---- compass rose (lower right) ----
fx, fy = 516, 612
compass = [f"<circle cx='{fx}' cy='{fy}' r='34' fill='none' stroke='{INK}' stroke-width='1.4'/>",
           f"<circle cx='{fx}' cy='{fy}' r='28' fill='none' stroke='{INK}' stroke-width='0.6' opacity='0.7'/>"]
for i in range(8):
    ang = math.radians(i * 45)
    long = (i % 2 == 0)
    L = 30 if long else 18
    w = 5.5 if long else 3.6
    tip = (fx + L * math.cos(ang - math.pi / 2), fy + L * math.sin(ang - math.pi / 2))
    left = (fx + w * math.cos(ang - math.pi / 2 + math.pi / 2), fy + w * math.sin(ang - math.pi / 2 + math.pi / 2))
    right = (fx + w * math.cos(ang - math.pi / 2 - math.pi / 2), fy + w * math.sin(ang - math.pi / 2 - math.pi / 2))
    fill = INK if (i % 2 == 0 and i % 4 == 0) else "none"
    compass.append(f"<path d='M {tip[0]:.1f} {tip[1]:.1f} L {left[0]:.1f} {left[1]:.1f} L {right[0]:.1f} {right[1]:.1f} Z' fill='{fill}' stroke='{INK}' stroke-width='0.9'/>")
compass.append(f"<circle cx='{fx}' cy='{fy}' r='3.2' fill='{RUST}' stroke='{INK}' stroke-width='0.9'/>")
compass.append(f"<text x='{fx}' y='{fy - 40}' font-family='Cinzel, serif' font-size='15' fill='{INK}' text-anchor='middle' letter-spacing='2'>N</text>")
compass.append(f"<text x='{fx + 40}' y='{fy + 4}' font-family='JetBrainsMono Nerd Font, monospace' font-size='8' fill='{INK}'>E</text>")
compass.append(f"<text x='{fx}' y='{fy + 48}' font-family='JetBrainsMono Nerd Font, monospace' font-size='8' fill='{INK}' text-anchor='middle'>S</text>")
compass.append(f"<text x='{fx - 44}' y='{fy + 4}' font-family='JetBrainsMono Nerd Font, monospace' font-size='8' fill='{INK}'>W</text>")
parts.append("<g>" + "".join(compass) + "</g>")

# ---- corner labels ----
parts.append(f"""<g font-family='JetBrainsMono Nerd Font, monospace' font-size='9' fill='{INK}' opacity='0.75' letter-spacing='1'>
<text x='30' y='42'>N 47° 25′</text>
<text x='30' y='{H-30}'>STA. 042</text>
<text x='{W-30}' y='{H-30}' text-anchor='end'>E 12° 55′</text>
<text x='{W-30}' y='42' text-anchor='end'>FIG. I</text>
</g>""")

svg = f"""<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {W} {H}' role='img' aria-label='Hand-drawn topographic plate of the interior: contour lines, a dotted route, a constellation and a compass rose'>
<defs>
<radialGradient id='tone' cx='0.5' cy='0.49' r='0.62'>
<stop offset='0%' stop-color='rgba(43,38,32,0.075)'/>
<stop offset='62%' stop-color='rgba(43,38,32,0.035)'/>
<stop offset='100%' stop-color='rgba(43,38,32,0)'/>
</radialGradient>
</defs>
<rect x='0' y='0' width='{W}' height='{H}' fill='none'/>
<rect x='27' y='27' width='{W-54}' height='{H-54}' fill='url(#tone)'/>
{"".join(parts)}
</svg>"""

with open("assets/survey-plate.svg", "w") as f:
    f.write(svg)
print("written", len(svg))
