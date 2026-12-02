"""`nexus-lite pyexec`: run a Python file in a persistent, restricted, PHI-scanned per-workspace kernel.

    nexus-lite pyexec [options] <file.py> [args...]     run the file in the kernel's persistent globals
    nexus-lite pyexec --reset                           drop the kernel's variables (kernel keeps running)
    nexus-lite pyexec --stop                            stop the kernel

Workspace = the current directory (``--workspace DIR`` or ``$NEXUS_PYEXEC_WORKSPACE`` override). The kernel lives in
``<workspace>/.nexus/pyexec/`` (``kernel.sock``, ``kernel.pid``, ``kernel.log``). The first call starts it detached in
its own session (``start_new_session``), so a caller that kills its process group when the call ends (loom does) does
not take the kernel with it. The kernel stops after an idle timeout (``$NEXUS_PYEXEC_IDLE`` seconds, default 1800).

Exit codes: 0 ok, 1 error in the script (traceback on stderr), 2 usage, 3 PHI found in the output (redacted, or with
``--phi-strict`` nothing is printed), 124 timeout, 125 kernel could not be started or died. Design, limits and the
honesty note on what the restrictions are (and are not): docs/pyexec.md.

Stdlib only. The kernel is `nexus_lite.pyexec_kernel`.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import List, Optional, Sequence

from .pyexec_kernel import DEFAULT_GRACE, DEFAULT_WALL, PID_NAME, SOCK_NAME, unix_call

EXIT_OK, EXIT_ERROR, EXIT_USAGE, EXIT_PHI, EXIT_TIMEOUT, EXIT_KERNEL = 0, 1, 2, 3, 124, 125
START_TIMEOUT = 15.0
# The kernel's whole environment: no inherited secrets. NEXUS_PYEXEC_* are the host's own knobs.
_ENV_KEEP = ("PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "PYTHONPATH")

_BOOT = ("import sys; sys.path[:] = [p for p in sys.path if p]; "  # drop '' (cwd): the workspace cannot shadow the stdlib
         "from nexus_lite.pyexec_kernel import main; sys.exit(main())")


def workspace_root(arg: Optional[str] = None) -> str:
    return os.path.realpath(arg or os.environ.get("NEXUS_PYEXEC_WORKSPACE") or os.getcwd())


def _dir(ws: str) -> str:
    return os.path.join(ws, ".nexus", "pyexec")


def _kernel_env(ws: str) -> dict:
    env = {k: os.environ[k] for k in _ENV_KEEP if k in os.environ}
    env.update({k: v for k, v in os.environ.items() if k.startswith("NEXUS_PYEXEC_")})
    pkg_parent = str(Path(__file__).resolve().parent.parent)  # a source checkout works without an install
    env["PYTHONPATH"] = os.pathsep.join(p for p in (pkg_parent, env.get("PYTHONPATH", "")) if p)
    home = os.path.join(_dir(ws), "home")
    tmp = os.path.join(_dir(ws), "tmp")
    for d in (home, tmp):
        os.makedirs(d, mode=0o700, exist_ok=True)
    env.update({"HOME": home, "TMPDIR": tmp, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUNBUFFERED": "1"})
    env.setdefault("PATH", "/usr/bin:/bin")
    return env


def _connect(ws: str, timeout: float = 5.0) -> Optional[socket.socket]:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        unix_call(os.path.join(_dir(ws), SOCK_NAME), s.connect)
        return s
    except OSError:
        s.close()
        return None


def _spawn(ws: str) -> subprocess.Popen:
    log = open(os.path.join(_dir(ws), "kernel.log"), "ab")
    try:
        return subprocess.Popen(
            [sys.executable, "-c", _BOOT, ws], cwd=ws, env=_kernel_env(ws), stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=log, close_fds=True, start_new_session=True)
    finally:
        log.close()


def ensure_kernel(ws: str) -> socket.socket:
    """A connected socket to the workspace's kernel, starting one (detached) when none answers."""
    s = _connect(ws)
    if s:
        return s
    os.makedirs(_dir(ws), mode=0o700, exist_ok=True)
    os.chmod(_dir(ws), 0o700)
    with open(os.path.join(_dir(ws), "start.lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # concurrent first calls start one kernel
        s = _connect(ws)
        if s:
            return s
        with contextlib.suppress(OSError):
            os.unlink(os.path.join(_dir(ws), SOCK_NAME))  # nobody answered: a stale socket from a dead kernel
        proc = _spawn(ws)
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline:
            s = _connect(ws)
            if s:
                return s
            if proc.poll() is not None:
                break
            time.sleep(0.05)
    raise RuntimeError(f"pyexec kernel did not start (see {os.path.join(_dir(ws), 'kernel.log')})")


def _exchange(s: socket.socket, req: dict, timeout: float) -> Optional[dict]:
    s.settimeout(timeout)
    try:
        s.sendall((json.dumps(req) + "\n").encode())
        chunks = []
        while True:
            c = s.recv(65536)
            if not c:
                break
            chunks.append(c)
    except OSError:
        return None
    finally:
        s.close()
    try:
        return json.loads(b"".join(chunks).decode("utf-8", "replace"))
    except ValueError:
        return None


def _emit(resp: dict) -> int:
    for stream, key in ((sys.stdout, "stdout"), (sys.stderr, "stderr")):
        if resp.get(key):
            stream.write(resp[key])
            stream.flush()
    return int(resp.get("rc", EXIT_ERROR))


def stop(ws: str) -> int:
    """Stop the kernel: ask it over the socket, else SIGTERM a pid that is verifiably a pyexec kernel."""
    s = _connect(ws)
    if s:
        resp = _exchange(s, {"op": "stop"}, 10)
        if resp:
            return _emit(resp)
    pid_file = os.path.join(_dir(ws), PID_NAME)
    try:
        pid = int(Path(pid_file).read_text().strip())
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes()
    except (OSError, ValueError):
        print("pyexec: no kernel running")
        return EXIT_OK
    if b"pyexec_kernel" in cmd:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGTERM)
        print("pyexec: kernel terminated")
    else:
        print("pyexec: no kernel running")
    for p in (pid_file, os.path.join(_dir(ws), SOCK_NAME)):
        with contextlib.suppress(OSError):
            os.unlink(p)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="nexus-lite pyexec", description="Run a Python file in a persistent, restricted, PHI-scanned kernel "
        "(one per workspace; the first call starts it). Variables survive across calls.",
        epilog="exit codes: 0 ok, 1 script error, 2 usage, 3 PHI in output (redacted), 124 timeout, 125 kernel unavailable")
    p.add_argument("--reset", action="store_true", help="drop the kernel's variables and exit")
    p.add_argument("--stop", action="store_true", help="stop the kernel and exit")
    p.add_argument("--phi-strict", action="store_true", help="on a PHI hit print nothing at all and exit 3")
    p.add_argument("--phi-profile", choices=("aggressive", "conservative"), default=None,
                   help="PHI detector profile (default: $NEXUS_PHI_PROFILE or conservative)")
    p.add_argument("--timeout", type=float, default=None, metavar="SEC", help=f"wall limit per call (default {DEFAULT_WALL:g})")
    p.add_argument("--cpu-timeout", type=float, default=None, metavar="SEC", help="CPU-time limit per call (default 60)")
    p.add_argument("--workspace", default=None, metavar="DIR", help="workspace root (default: current directory)")
    p.add_argument("file", nargs="?", help="Python file to run (must be inside the workspace)")
    p.add_argument("args", nargs=argparse.REMAINDER, help="arguments for the script (sys.argv[1:])")
    return p


def cli_main(argv: Sequence[str]) -> int:
    """`nexus-lite pyexec ...`; argv excludes the leading 'pyexec'."""
    p = build_parser()
    a = p.parse_args(list(argv))
    ws = workspace_root(a.workspace)
    try:
        if a.stop:
            return stop(ws)
        if a.reset:
            s = _connect(ws)
            if not s:
                print("pyexec: no kernel running")
                return EXIT_OK
            resp = _exchange(s, {"op": "reset"}, 10)
            return _emit(resp) if resp else _fail("kernel did not answer")
        if not a.file:
            p.print_usage(sys.stderr)
            return EXIT_USAGE
        wall = a.timeout if a.timeout else float(os.environ.get("NEXUS_PYEXEC_WALL") or DEFAULT_WALL)
        req = {"op": "run", "path": os.path.abspath(a.file), "args": a.args, "wall": a.timeout, "cpu": a.cpu_timeout,
               "phi_strict": a.phi_strict, "profile": a.phi_profile}
        grace = float(os.environ.get("NEXUS_PYEXEC_GRACE") or DEFAULT_GRACE)
        resp = _exchange(ensure_kernel(ws), req, wall + grace + 30)
        if resp is None:
            return _fail("kernel died during the call (memory limit or crash; state lost); the next call starts a fresh kernel")
        return _emit(resp)
    except RuntimeError as e:
        return _fail(str(e))


def _fail(msg: str) -> int:
    print(f"pyexec: {msg}", file=sys.stderr)
    return EXIT_KERNEL
