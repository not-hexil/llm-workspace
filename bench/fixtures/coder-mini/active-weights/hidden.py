import random, time
from active import active_stats
def slow(I, Q):
    o = []
    for t in Q:
        a = [i for i in I if i[1] <= t < i[2]]; b = None
        for i in a:
            if b is None or i[3] > b[3]: b = i
        o.append((len(a), sum(i[3] for i in a), b[0] if b else None))
    return o
r = random.Random(5)
for n in range(600):
    I = [(f"i{r.randint(0, 9)}", (s := r.randint(-5, 15)), s + r.randint(-2, 8), r.randint(-3, 4)) for _ in range(n % 13)]
    Q = [r.randint(-7, 25) for _ in range(12)]; ci, cq = list(I), list(Q)
    assert active_stats(I, Q) == slow(I, Q), (I, Q); assert (I, Q) == (ci, cq), "arguments were modified"
N = 100000; I = [(i, (s := r.randint(0, 10**6)), s + r.randint(1, 10**6), r.randint(1, 10**6)) for i in range(N)]
Q = [r.randint(0, 2 * 10**6) for _ in range(N)]; t = time.perf_counter(); out = active_stats(I, Q); t = time.perf_counter() - t
assert t < 8, f"too slow: {t:.1f}s"
for j in range(0, N, 5000): assert out[j] == slow(I, [Q[j]])[0]
print("PASS")
