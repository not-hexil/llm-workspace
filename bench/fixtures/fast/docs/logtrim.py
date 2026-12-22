#!/usr/bin/env python3
"""logtrim: keep log files under a size budget by deleting or compressing the oldest files."""
import argparse
import gzip
import os
import shutil
import sys
import time
from pathlib import Path

EXIT_OK, EXIT_USAGE, EXIT_BUDGET = 0, 2, 3


def parse_size(s: str) -> int:
    units = {"K": 1 << 10, "M": 1 << 20, "G": 1 << 30}
    s = s.strip().upper()
    if s[-1] in units:
        return int(float(s[:-1]) * units[s[-1]])
    return int(s)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="logtrim", description=__doc__)
    ap.add_argument("dir", type=Path, help="directory that holds the log files")
    ap.add_argument("--max-size", type=parse_size, required=True,
                    help="total size budget, e.g. 500M or 2G (K/M/G suffixes)")
    ap.add_argument("--pattern", default="*.log*", help="glob of files to manage (default: *.log*)")
    ap.add_argument("--compress-after", type=int, default=1, metavar="DAYS",
                    help="gzip uncompressed files older than DAYS days before deleting anything (default: 1; 0 disables)")
    ap.add_argument("--keep", type=int, default=3, metavar="N",
                    help="never delete the N newest files, even over budget (default: 3)")
    ap.add_argument("-n", "--dry-run", action="store_true", help="print actions without changing files")
    ap.add_argument("-q", "--quiet", action="store_true", help="only print errors")
    a = ap.parse_args(argv)

    if not a.dir.is_dir():
        print(f"logtrim: not a directory: {a.dir}", file=sys.stderr)
        return EXIT_USAGE

    def say(msg: str) -> None:
        if not a.quiet:
            print(msg)

    now = time.time()
    files = sorted((p for p in a.dir.glob(a.pattern) if p.is_file() and not p.is_symlink()),
                   key=lambda p: p.stat().st_mtime)            # oldest first
    if a.compress_after > 0:
        for p in files[: max(0, len(files) - a.keep)]:
            if p.suffix != ".gz" and now - p.stat().st_mtime > a.compress_after * 86400:
                say(f"compress {p}")
                if not a.dry_run:
                    with p.open("rb") as src, gzip.open(f"{p}.gz", "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    shutil.copystat(p, f"{p}.gz")
                    p.unlink()
        files = sorted((p for p in a.dir.glob(a.pattern) if p.is_file() and not p.is_symlink()),
                       key=lambda p: p.stat().st_mtime) if not a.dry_run else files

    total = sum(p.stat().st_size for p in files)
    deletable = files[: max(0, len(files) - a.keep)]
    for p in deletable:
        if total <= a.max_size:
            break
        say(f"delete {p} ({p.stat().st_size} bytes)")
        total -= p.stat().st_size
        if not a.dry_run:
            p.unlink()
    if total > a.max_size:
        print(f"logtrim: still {total} bytes over budget {a.max_size} (protected by --keep {a.keep})", file=sys.stderr)
        return EXIT_BUDGET
    say(f"total {total} bytes, budget {a.max_size}")
    return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
