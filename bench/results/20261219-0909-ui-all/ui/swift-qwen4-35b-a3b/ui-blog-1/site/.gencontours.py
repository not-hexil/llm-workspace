import math

PEAKS = [(0.28,0.42,0.16,1.0),(0.72,0.30,0.13,0.85),(0.55,0.78,0.18,0.95),(0.12,0.86,0.10,0.6)]

def h(x,y):
    v = 0.0
    for px,py,r,a in PEAKS:
        d2 = (x-px)**2 + (y-py)**2
        v += a*math.exp(-d2/(2*r*r))
    v += 0.05*math.sin(5.1*x+1.3)*math.cos(4.3*y-0.7)
    return v

def contour_paths(level, w, hgt, n=100):
    sx, sy = w/n, hgt/n
    def val(i,j): return h(i/n, j/hgt)
    d = []
    for i in range(n):
        for j in range(n):
            tl,tr,br,bl = val(i,j),val(i+1,j),val(i+1,j+1),val(i,j+1)
            idx=(tl>level)*8+(tr>level)*4+(br>level)*2+(bl>level)*1
            if idx in (0,15): continue
            def interp(a,b,pa,pb):
                t=(level-pa)/(pb-pa) if pb!=pa else 0.5
                return (a[0]+(b[0]-a[0])*t, a[1]+(b[1]-a[1])*t)
            top=interp((i*sx,j*sy),((i+1)*sx,j*sy),tl,tr)
            right=interp(((i+1)*sx,j*sy),((i+1)*sx,(j+1)*sy),tr,br)
            bot=interp((i*sx,(j+1)*sy),((i+1)*sx,(j+1)*sy),bl,br)
            left=interp((i*sx,j*sy),(i*sx,(j+1)*sy),tl,bl)
            cases={1:[left,bot],2:[bot,right],3:[left,right],4:[top,right],
                   5:[top,left],6:[top,bot],7:[top,left],8:[top,left],
                   9:[top,bot],10:[top,right],11:[top,right],12:[left,right],
                   13:[bot,right],14:[left,bot]}
            a,b = cases[idx][0], cases[idx][1]
            d.append("M%.1f %.1fL%.1f %.1f"%(a[0],a[1],b[0],b[1]))
    return " ".join(d)

def svg(w,hgt,levels,stroke,alpha):
    out='<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" preserveAspectRatio="xMidYMid slice">'%(w,hgt)
    n=len(levels)
    for i,lv in enumerate(levels):
        a=round(alpha*(0.45+0.55*(i/max(1,n-1))),3)
        out+='<path d="%s" fill="none" stroke="%s" stroke-width="1.2" stroke-opacity="%s" stroke-linecap="round"/>'%(contour_paths(lv,w,hgt,n=90),stroke,a)
    return out+'</svg>'

levels=[0.16,0.22,0.29,0.36,0.44,0.52,0.61,0.71,0.82,0.93]
open("assets/contours.svg","w").write(svg(1200,800,levels,"#41503c",0.9))
open("assets/contours-faint.svg","w").write(svg(1200,800,levels,"#41503c",0.14))
print("ok")