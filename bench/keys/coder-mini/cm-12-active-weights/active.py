import heapq
def active_stats(intervals, queries):
    iv = [(s, e, w, k, i) for k, (i, s, e, w) in enumerate(intervals) if s < e]
    st = sorted(iv, key=lambda x: x[0]); en = sorted(iv, key=lambda x: x[1])
    out = [None] * len(queries); a = b = tot = 0; h = []
    for q in sorted(range(len(queries)), key=lambda j: queries[j]):
        t = queries[q]
        while a < len(st) and st[a][0] <= t:
            s, e, w, k, i = st[a]; heapq.heappush(h, (-w, k, e, i)); tot += w; a += 1
        while b < len(en) and en[b][1] <= t: tot -= en[b][2]; b += 1
        while h and h[0][2] <= t: heapq.heappop(h)
        out[q] = (a - b, tot, h[0][3] if h else None)
    return out
