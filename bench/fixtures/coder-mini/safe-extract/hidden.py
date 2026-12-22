import io, os, tarfile, tempfile
from safe_extract import extract, UnsafeArchive
def tar(*ms, mode="w"):
    b = io.BytesIO()
    with tarfile.open(fileobj=b, mode=mode) as t:
        for m in ms:
            i = tarfile.TarInfo(m[0]); d = m[1] if isinstance(m[1], bytes) else b""; i.size = len(d)
            for k, v in (m[2] if len(m) > 2 else {}).items(): setattr(i, k, v)
            t.addfile(i, io.BytesIO(d))
    return b.getvalue()
def tree(d): return sorted((os.path.relpath(os.path.join(r, x), d)) for r, a, b in os.walk(d) for x in a + b)
os.umask(0o077)
D = {"type": tarfile.DIRTYPE, "mode": 0o755}
with tempfile.TemporaryDirectory() as t:
    for mode in ("w", "w:gz", "w:xz"):
        d = tempfile.mkdtemp(dir=t)
        got = extract(tar(("z/run", b"#!", {"mode": 0o4711}), ("d", None, D), ("a/b/c.txt", b"hey", {"mode": 0o666}), ("./e..f", b"1"), mode=mode), d, 6)
        assert [os.path.normpath(g) for g in got] == ["a/b/c.txt", "e..f", "z/run"], got
        assert open(f"{d}/a/b/c.txt").read() == "hey" and os.path.isdir(f"{d}/d")
        assert os.stat(f"{d}/z/run").st_mode & 0o7777 == 0o755 and os.stat(f"{d}/a/b/c.txt").st_mode & 0o7777 == 0o644
    d = tempfile.mkdtemp(dir=t); extract(tar(("f", b"old!")), d, 9); extract(tar(("f", b"new")), d, 9); assert open(f"{d}/f").read() == "new"
    S, H = {"type": tarfile.SYMTYPE, "linkname": "/etc"}, {"type": tarfile.LNKTYPE, "linkname": "good"}
    bad = {"dotdot": ("../x", b"1"), "inner dotdot": ("a/../../x", b"1"), "harmless dotdot": ("a/../x", b"1"), "absolute": ("/tmp/x", b"1"), "symlink": ("l", None, S), "hardlink": ("l", None, H),
           "fifo": ("p", None, {"type": tarfile.FIFOTYPE}), "device": ("n", None, {"type": tarfile.CHRTYPE}), "size": ("big", b"x" * 100), "dir dotdot": ("../q", None, D)}
    for name, m in bad.items():
        d = tempfile.mkdtemp(dir=t)
        try: extract(tar(("sub/good", b"ok"), m, ("after", b"1")), d, 50)
        except UnsafeArchive: pass
        else: raise SystemExit(f"accepted: {name}")
        assert tree(d) == [], f"{name}: wrote {tree(d)}"
    for data in (b"", b"junk" * 300, tar(("f", b"x" * 5000), mode="w:gz")[:60]):
        d = tempfile.mkdtemp(dir=t)
        try: extract(data, d, 10**6)
        except UnsafeArchive: pass
        else: raise SystemExit("accepted junk")
        assert tree(d) == []
    out = tempfile.mkdtemp(dir=t); open(f"{out}/v", "w").write("keep")
    for name in ("ln/x", "fl"):
        d = tempfile.mkdtemp(dir=t); os.symlink(out, f"{d}/ln"); os.symlink(f"{out}/v", f"{d}/fl"); b = tree(d)
        try: extract(tar(("ok", b"1"), (name, b"evil")), d, 50)
        except UnsafeArchive: pass
        else: raise SystemExit(f"wrote via existing symlink {name}")
        assert tree(d) == b and os.listdir(out) == ["v"] and open(f"{out}/v").read() == "keep"
print("PASS")
