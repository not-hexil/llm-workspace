import random, sqlite3
from collections import defaultdict
q = open("query.sql").read()
for seed in range(40):
    r = random.Random(seed); db = sqlite3.connect(":memory:"); db.executescript(open("schema.sql").read())
    names = [f"c{i}" for i in range(6)]; r.shuffle(names); db.executemany("INSERT INTO customers VALUES(?,?)", enumerate(names))
    rev, cnt = defaultdict(int), defaultdict(int)
    for o in range(r.choice((0, 8, 40))):
        c, y, m = r.randrange(6), r.choice((2025, 2026, 2026, 2026, 2027)), r.choice((1, 2, 12))
        st = r.choice(("completed", "completed", "completed", "refunded", "pending"))
        db.execute("INSERT INTO orders VALUES(?,?,?,?)", (o, c, f"{y}-{m:02}-{r.choice((1, 28, 31 if m != 2 else 27)):02} 23:59:59", st))
        items = [(o, r.randint(1, 3), r.choice((100, 200, 250))) for _ in range(r.choice((0, 1, 1, 2, 3)))]
        db.executemany("INSERT INTO order_items VALUES(?,?,?)", items)
        if st == "completed" and y == 2026:
            k = (f"2026-{m:02}", names[c]); rev[k] += sum(a * b for _, a, b in items); cnt[k] += 1
    want = []
    for mon in sorted({k[0] for k in cnt}):
        rows = [(n, rev[mon, n], cnt[mon, n]) for (mm, n) in cnt if mm == mon]; tot = sum(x[1] for x in rows)
        for n, v, c in sorted(rows, key=lambda x: (-x[1], x[0])):
            if sum(x[1] > v for x in rows) < 2: want.append((mon, n, v, c, 100 * v / tot if tot else None))
    got = db.execute(q).fetchall()
    ok = len(got) == len(want) and all(g[:4] == w[:4] and ((g[4] is None) == (w[4] is None)) and (w[4] is None or abs(g[4] - w[4]) <= .0501) for g, w in zip(got, want))
    if not ok: raise SystemExit(f"seed {seed}\nwant {want}\ngot  {got}")
print("PASS")
