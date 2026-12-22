import io, os, tarfile, zlib, lzma
class UnsafeArchive(Exception): pass
def extract(data, dest, max_total):
    files, dirs, total = {}, [], 0
    if not data: raise UnsafeArchive("empty")
    try:
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for m in t:
                parts = m.name.split("/")
                if m.name.startswith("/") or ".." in parts or not (m.isreg() or m.isdir()): raise UnsafeArchive(m.name)
                rel = os.path.normpath(m.name); cur = dest
                for p in rel.split("/"):
                    cur = os.path.join(cur, p)
                    if os.path.islink(cur): raise UnsafeArchive(m.name)
                if m.isdir(): dirs.append(rel); continue
                total += m.size
                if total > max_total: raise UnsafeArchive("too big")
                b = t.extractfile(m).read()
                if len(b) != m.size: raise UnsafeArchive("truncated")
                files[rel] = (b, 0o755 if m.mode & 0o100 else 0o644)
    except (tarfile.TarError, EOFError, OSError, zlib.error, lzma.LZMAError, ValueError) as e: raise UnsafeArchive(str(e)) from e
    for d in dirs: os.makedirs(os.path.join(dest, d), exist_ok=True)
    for rel, (b, mode) in files.items():
        p = os.path.join(dest, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as f: f.write(b)
        os.chmod(p, mode)
    return sorted(files)
