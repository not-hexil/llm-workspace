"""Brute-force answer keys for the planner exact-answer tasks. Run: python3 -I keys/planner_answers.py"""
from functools import lru_cache
from itertools import combinations, product

# P1: 2-worker non-preemptive scheduling with precedence, exact optimum by search.
DUR = {"A": 3, "B": 5, "C": 6, "D": 2, "E": 1, "F": 5, "G": 5, "H": 6}
DEP = {"A": "", "B": "A", "C": "AB", "D": "AB", "E": "BD", "F": "E", "G": "C", "H": "B"}
def p1():
    jobs = tuple(DUR)
    best = [10**9]
    def dfs(t, done, running):            # running: tuple of (finish_time, job)
        if len(done) + len(running) == len(jobs) and not running:
            best[0] = min(best[0], t); return
        if t >= best[0]: return
        ready = [j for j in jobs if j not in done and all(d in done for d in DEP[j]) and j not in [r[1] for r in running]]
        free = 2 - len(running)
        opts = []
        for k in range(min(free, len(ready)), -1, -1):
            for combo in combinations(ready, k):
                opts.append(combo)
        for combo in opts:
            run = running + tuple((t + DUR[j], j) for j in combo)
            if not run:
                continue
            nt = min(r[0] for r in run)
            fin = {r[1] for r in run if r[0] == nt}
            dfs(nt, done | fin, tuple(r for r in run if r[0] != nt))
    dfs(0, frozenset(), ())
    return best[0]

# P2: 2-way set-associative LRU cache, 4 sets, 16-byte lines; count misses.
ADDR = [0x030, 0x104, 0x0C0, 0x020, 0x050, 0x104, 0x090, 0x044, 0x104, 0x010, 0x104, 0x000, 0x090, 0x040, 0x0C0, 0x030]
def p2():
    sets = {i: [] for i in range(4)}
    miss = 0
    for a in ADDR:
        line = a // 16; s = line % 4; tag = line // 4
        ways = sets[s]
        if tag in ways:
            ways.remove(tag); ways.append(tag)
        else:
            miss += 1
            if len(ways) == 2: ways.pop(0)
            ways.append(tag)
    return miss

# P3: x86_64 4-level paging indices.
def p3():
    va = 0x00007F3A12345678
    return [(va >> 39) & 511, (va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511, va & 0xFFF]

# P4: buddy allocator, 64 KiB, 4 KiB min block, lowest-address policy.
def p4():
    MIN, TOP = 4, 64                       # KiB
    free = {64: [0], 32: [], 16: [], 8: [], 4: []}
    def size_for(n):
        s = MIN
        while s < n: s *= 2
        return s
    def alloc(n):
        s = size_for(n); k = s
        while k <= TOP and not free[k]: k *= 2
        if k > TOP: return None
        addr = min(free[k]); free[k].remove(addr)
        while k > s:
            k //= 2; free[k].append(addr + k)
        return (addr, s)
    def release(block):
        addr, s = block
        while s < TOP:
            buddy = addr ^ s
            if buddy in free[s]:
                free[s].remove(buddy); addr = min(addr, buddy); s *= 2
            else:
                break
        free[s].append(addr)
    a = alloc(5); b = alloc(4); c = alloc(12); release(a); d = alloc(8); release(b); e = alloc(20); f = alloc(16)
    return d[0], e[0] if e else "fail", f[0] if f else "fail"

# P6: rate-monotonic response-time analysis.
TASKS = [(1, 5), (2, 8), (3, 12), (4, 20)]
def p6():
    C, T = TASKS[-1]; hp = TASKS[:-1]
    R = C
    while True:
        nr = C + sum(-(-R // Tj) * Cj for Cj, Tj in hp)
        if nr == R or nr > T: return nr
        R = nr

# P7: liars puzzle, exactly two compromised (liars).
def p7():
    sols = []
    for bad in combinations("ABCDE", 2):
        c = {x: x in bad for x in "ABCDE"}
        st = {
            "A": c["B"],
            "B": (not c["C"]) and (not c["D"]),
            "C": c["A"] or c["E"],
            "D": (c["A"] + c["C"]) == 1,
            "E": c["D"],
        }
        if all(st[x] != c[x] for x in "ABCDE"):   # honest -> true, compromised -> false
            sols.append("".join(bad))
    return sols

# P8: 32-bit x where x & (x-1) has exactly one bit set and x % 3 == 0.
def p8():
    n = 0
    for i, j in combinations(range(32), 2):
        x = (1 << i) | (1 << j)
        assert bin(x & (x - 1)).count("1") == 1
        n += x % 3 == 0
    # cross-check by brute force on 16-bit, against the same formula
    m16 = sum(1 for x in range(1 << 16) if bin(x & (x - 1)).count("1") == 1 and x % 3 == 0)
    f16 = sum(1 for i, j in combinations(range(16), 2) if ((1 << i) | (1 << j)) % 3 == 0)
    assert m16 == f16
    return n

print("P1 makespan:", p1())
print("P2 misses:", p2())
print("P3 indices:", p3())
print("P4 d,e,f offsets KiB:", p4())
print("P6 response time:", p6())
print("P7 compromised:", p7())
print("P8 count:", p8())
