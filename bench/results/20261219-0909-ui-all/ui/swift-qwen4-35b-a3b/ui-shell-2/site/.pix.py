import json, math, sys
from PIL import Image

REG = {"rail":(18,18,84,1062),"topbar":(102,18,1902,74),"stage":(102,88,1290,1062),
       "clock":(356,235,1036,915),"dash":(1308,88,1902,1062),
       "media":(1308,88,1902,316),"sys":(1308,330,1902,541),"cal":(1308,555,1902,914),
       "notif":(1308,928,1902,1062),"gap":(1100,900,1290,1050)}

def stats(im, box):
    c = im.crop(box).convert("L")
    px = list(c.getdata()); n = len(px)
    s = sorted(px)
    return dict(mean=round(sum(px)/n,1), p10=s[int(.1*n)], p90=s[int(.9*n)],
                mx=s[-1], std=round((sum((v-sum(px)/n)**2 for v in px)/n)**.5,1))

def contrast(a,b):
    def L(v):
        v/=255
        return v/12.92 if v<=.03928 else ((v+.055)/1.055)**2.4
    l1,l2 = L(max(a,b)), L(min(a,b))
    return round((l1+.05)/(l2+.05),2)

for w in (1,2,3):
    im = Image.open(f"/work/inspect/w{w}.png").convert("RGB")
    g = im.convert("L")
    print(f"── wall {w}  size={im.size}")
    for k,b in REG.items():
        st = stats(im,b)
        print(f"  {k:7s} mean={st['mean']:6.1f} p10={st['p10']:4d} p90={st['p90']:4d} max={st['mx']:4d} std={st['std']:5.1f}")
    # radial structure through the clock: sample a ring, look for periodic ink
    cx, cy, R = 696, 575, 306
    ring = []
    for i in range(720):
        a = i*math.pi/360
        x = int(cx + R*math.sin(a)); y = int(cy - R*math.cos(a))
        ring.append(g.getpixel((x,y)))
    print("   case-edge ring: min=%d max=%d std=%.1f" % (min(ring), max(ring),
          (sum((v-sum(ring)/720)**2 for v in ring)/720)**.5))
    # brightness of the four sub-dials vs dial background
    for name,(x,y) in {"moon":(0,-150),"date":(150,0),"sec":(0,150),"res":(-150,0)}.items():
        st = stats(im,(cx+x-52,cy+y-52,cx+x+52,cy+y+52))
        print(f"   sub {name:5s} mean={st['mean']:6.1f} std={st['std']:5.1f} max={st['mx']}")
    st = stats(im,(cx-120,cy-120,cx+120,cy+120)); print(f"   dial-centre mean={st['mean']:.1f} std={st['std']:.1f}")