import os, re, subprocess, tempfile
names = ["db", "db-old", "my docs", "a*b", "it's \"x\"", "new\nline", "-rf", "$(touch pwn)", "[ab]", "back\\slash"]
dates = ["20251231", "20260101", "20260215", "20261130", "20240229"]
def run(cwd, *a): return subprocess.run(["bash", os.path.abspath("prune.sh"), *a], cwd=cwd, capture_output=True, timeout=30)
def fill(d):
    for n in names:
        for i, x in enumerate(dates):
            p = f"{d}/{n}-{x}.tar.gz"; open(p, "w").close(); os.utime(p, (i * 1000, i * 1000))
    for x in ("db-2026010.tar.gz", "db-20260101.tar", "-20260101.tar.gz", "db-20260101.tar.gz.bak", "notes"): open(f"{d}/{x}", "w").close()
    os.mkdir(f"{d}/db-20200101.tar.gz"); os.symlink("notes", f"{d}/db-20190101.tar.gz")
    os.mkdir(f"{d}/sub"); open(f"{d}/sub/db-20200101.tar.gz", "w").close()
def want(keep): return {f"{n}-{x}.tar.gz" for n in names for x in sorted(dates, reverse=True)[keep:]}
def ls(d): return {os.path.relpath(os.path.join(r, f), d) for r, ds, fs in os.walk(d) for f in fs + ds}
for arg, keep in (("2", 2), ("0", 0), ("08", 8), ("1", 1)):
    with tempfile.TemporaryDirectory() as t:
        d = f"{t}/-dir x"; os.mkdir(d); fill(d); before = ls(d)
        r = run(t, "--dry-run", "-dir x", arg); got = r.stdout.split(b"\0")
        assert r.returncode == 0 and got.pop() == b"", (arg, r)
        got = [os.path.normpath(g.decode()) for g in got]
        assert sorted(got) == sorted(f"-dir x/{w}" for w in want(keep)), (arg, sorted(got)); assert ls(d) == before, "dry run changed files"
        r = run(t, "-dir x", arg); assert r.returncode == 0 and r.stdout == b"", r
        assert ls(d) == before - want(keep), (arg, before - want(keep) ^ ls(d)); assert not os.path.exists(f"{t}/pwn")
with tempfile.TemporaryDirectory() as t:
    os.mkdir(f"{t}/e"); assert run(t, "e", "1").returncode == 0; fill(f"{t}/e"); b = ls(f"{t}/e")
    for a in ((), ("e",), ("e", "-1"), ("e", "x"), ("e", ""), ("e", "1", "2"), ("nope", "1"), ("e/notes", "1"), ("--dry-run", "e")):
        r = run(t, *a); assert r.returncode == 2 and r.stderr and not r.stdout, (a, r)
    assert ls(f"{t}/e") == b
print("PASS")
