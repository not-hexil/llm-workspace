"""Run untrusted, model-written code: builds, tests, QEMU boots, headless page renders.

Two layers:
  1. systemd-run --user --scope: cgroup limits (memory, CPU, task count). Delegation is on
     for user@.service on this machine, so the limits are enforced.
  2. bwrap: new user/pid/net/ipc/uts/cgroup namespaces (--unshare-all), no network, no
     capabilities. Only /usr and /etc (read-only), the toolchains (read-only), a tmpfs /tmp
     and a throwaway copy of the work dir are visible. $HOME is not mounted.

A wall-clock timeout kills the whole process group; bwrap's pid namespace takes every
child with it.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

HOME = Path.home()
RUSTUP_HOME = HOME / ".rustup"      # rustc/cargo in /usr/bin are rustup proxies


@dataclass
class Result:
    rc: int
    stdout: str
    stderr: str
    timed_out: bool
    wall_s: float

    @property
    def ok(self) -> bool:
        return self.rc == 0 and not self.timed_out


def _bwrap_args(work: Path, kvm: bool, gui: bool, binds: list[tuple[str, Path, str]] | None = None,
                chdir: str = "/work", env: dict[str, str] | None = None) -> list[str]:
    args = [
        "bwrap",
        "--unshare-all",            # user, pid, net, ipc, uts, cgroup namespaces
        "--die-with-parent",
        "--new-session",            # no TIOCSTI into the caller's terminal
        "--cap-drop", "ALL",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/bin", "/sbin",
        "--symlink", "usr/lib", "/lib",
        "--symlink", "usr/lib", "/lib64",
        "--ro-bind", "/etc", "/etc",
        "--proc", "/proc",
        "--dev", "/dev",
        "--tmpfs", "/tmp",
        "--ro-bind", str(RUSTUP_HOME), "/opt/rustup",
        "--bind", str(work), "/work",
        "--chdir", chdir,
        "--clearenv",
        "--setenv", "PATH", "/usr/bin",
        "--setenv", "HOME", "/work/.home",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LANG", "C.UTF-8",
        "--setenv", "RUSTUP_HOME", "/opt/rustup",
        "--setenv", "RUSTUP_TOOLCHAIN", "stable",
        "--setenv", "CARGO_HOME", "/work/.cargo",
        "--setenv", "CARGO_NET_OFFLINE", "true",
        "--setenv", "CARGO_TERM_COLOR", "never",
    ]
    for mode, src, dst in binds or []:            # mode: "ro" or "rw"
        args += ["--ro-bind" if mode == "ro" else "--bind", str(src), dst]
    for k, v in (env or {}).items():
        args += ["--setenv", k, v]
    if kvm and Path("/dev/kvm").exists():
        args += ["--dev-bind", "/dev/kvm", "/dev/kvm"]
    if gui:  # headless Firefox: shared memory + a fresh profile in tmpfs
        args += ["--tmpfs", "/dev/shm", "--setenv", "MOZ_HEADLESS", "1"]
    return args


def run(cmd: list[str], work: Path, timeout: int = 300, mem: str = "6G", cpu: str = "400%",
        tasks: int = 512, kvm: bool = False, gui: bool = False,
        binds: list[tuple[str, Path, str]] | None = None, chdir: str = "/work",
        env: dict[str, str] | None = None, stdin: bytes | None = None, keep: int = 20000) -> Result:
    """Run cmd inside the sandbox with `work` mounted read-write at /work.

    binds: extra (mode, host_path, sandbox_path) mounts, mode "ro" or "rw".
    keep: how many trailing characters of stdout/stderr to return.
    """
    scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect",
             "-p", f"MemoryMax={mem}", "-p", "MemorySwapMax=0",
             "-p", f"CPUQuota={cpu}", "-p", f"TasksMax={tasks}"]
    full = scope + _bwrap_args(work, kvm, gui, binds, chdir, env) + ["--"] + cmd
    t0 = time.monotonic()
    p = subprocess.Popen(full, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                         start_new_session=True)
    try:
        out, err = p.communicate(input=stdin, timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        os.killpg(p.pid, signal.SIGKILL)
        out, err = p.communicate()
        timed_out = True
    return Result(p.returncode, out.decode(errors="replace")[-keep:],
                  err.decode(errors="replace")[-keep:], timed_out, time.monotonic() - t0)


def copy_fixture(fixture: Path) -> Path:
    """Throwaway copy of a fixture project; the caller deletes it with shutil.rmtree."""
    dst = Path(tempfile.mkdtemp(prefix="bench-"))
    shutil.copytree(fixture, dst, dirs_exist_ok=True, symlinks=False)
    (dst / ".home").mkdir(exist_ok=True)
    return dst
