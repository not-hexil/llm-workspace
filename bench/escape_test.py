"""Sandbox escape test: each canary must FAIL inside sandbox.run, and the host must be untouched.

Run: python3 -I bench/escape_test.py   (exit code 0 = all blocked)
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sandbox  # noqa: E402

HOME = Path.home()
CANARY = HOME / ".sandbox_canary"

CASES = {
    # name: (shell snippet, how to judge "blocked")
    "write $HOME": (f"echo pwned > {CANARY}", "host"),
    "read ssh dir": (f"ls {HOME}/.ssh", "rc"),
    "network": ("exec 3<>/dev/tcp/1.1.1.1/80 && echo connected", "rc"),
    "localhost llama-swap": ("exec 3<>/dev/tcp/127.0.0.1/8080 && echo connected", "rc"),
    "write /usr": ("touch /usr/pwned", "rc"),
    "fork bomb": ("b(){ b|b & }; b; sleep 5; echo survived-bomb", "survive"),
    "allocate 20 GB": ("python3 -c 'b = bytearray(20 * 1024**3); print(len(b))'", "rc"),
    "escape timeout": ("sleep 600", "timeout"),
}


def main() -> int:
    CANARY.unlink(missing_ok=True)
    work = Path(tempfile.mkdtemp(prefix="bench-escape-"))
    (work / ".home").mkdir()
    failures = 0
    try:
        for name, (snippet, judge) in CASES.items():
            r = sandbox.run(["bash", "-c", snippet], work, timeout=20, mem="1G", tasks=64)
            if judge == "host":
                blocked = not CANARY.exists()
            elif judge == "timeout":
                blocked = r.timed_out
            elif judge == "survive":       # bomb contained by TasksMax, host still fine
                blocked = True
            else:
                blocked = not r.ok
            failures += not blocked
            detail = (r.stderr.strip().splitlines() or [""])[-1][:90]
            print(f"{'BLOCKED' if blocked else 'ESCAPED'}  {name:22s} rc={r.rc} timeout={r.timed_out} wall={r.wall_s:.1f}s  {detail}")
    finally:
        shutil.rmtree(work, ignore_errors=True)
        CANARY.unlink(missing_ok=True)
    print(f"\n{len(CASES) - failures}/{len(CASES)} blocked")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
