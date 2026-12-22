import random, time
from ttl_cache import TTLCache
class Clock:
    t = 0
    def __call__(self): return self.t
for bad in ((0, 5), (3, 0), (3, -1)):
    try: TTLCache(*bad, Clock())
    except ValueError: pass
    else: raise SystemExit(f"no ValueError for {bad}")
c = Clock(); x = TTLCache(2, 10, c)
x.put("a", None); assert x.get("a", 7) is None and x.get("zz", 7) == 7
c.t = 9; assert x.get("a", 7) is None
c.t = 10; assert x.get("a", 7) == 7 and len(x) == 0 and x.delete("a") is False
class Model:
    def __init__(s, cap, ttl, clock): s.c, s.ttl, s.k, s.d, s.n = cap, ttl, clock, {}, 0
    def purge(s): s.d = {k: v for k, v in s.d.items() if s.k() < v[1] + s.ttl}
    def get(s, k, df=None):
        s.purge()
        if k not in s.d: return df
        s.n += 1; s.d[k][2] = s.n; return s.d[k][0]
    def put(s, k, v):
        s.purge(); s.n += 1
        if k not in s.d and len(s.d) >= s.c: del s.d[min(s.d, key=lambda q: s.d[q][2])]
        s.d[k] = [v, s.k(), s.n]
    def delete(s, k): s.purge(); return s.d.pop(k, None) is not None
    def __len__(s): s.purge(); return len(s.d)
rng = random.Random(1)
for _ in range(300):
    c = Clock(); cap, ttl = rng.randint(1, 5), rng.randint(1, 8); a, b = TTLCache(cap, ttl, c), Model(cap, ttl, c)
    for i in range(120):
        c.t += rng.choice((0, 0, 1, 2)); k = rng.randint(0, 7); op = rng.random()
        if op < .45: a.put(k, i); b.put(k, i)
        elif op < .8: assert a.get(k, -1) == b.get(k, -1), "get differs"
        elif op < .9: assert a.delete(k) == b.delete(k), "delete differs"
        else: assert len(a) == len(b), "len differs"
c = Clock(); x = TTLCache(50000, 60000, c); t = time.perf_counter()
for i in range(200000): c.t += 1; x.put(i, i); x.get(i - 100); len(x)
assert time.perf_counter() - t < 6, "too slow: operations scan the cache"
print("PASS")
