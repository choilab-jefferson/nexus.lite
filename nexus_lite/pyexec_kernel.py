"""The pyexec kernel: one persistent, restricted Python process per workspace.

Started detached by `nexus-lite pyexec` (see `nexus_lite.pyexec`); never run by hand. It listens on the unix socket
``<workspace>/.nexus/pyexec/kernel.sock`` and serves one request per connection, one at a time:

    request  = one JSON line  {"op": "run"|"reset"|"stop"|"ping", "path", "args", "wall", "cpu", "phi_strict", "profile"}
    response = one JSON object {"rc", "stdout", "stderr", "phi"}, then the connection closes

``run`` execs the file in the kernel's persistent globals with ``sys.argv`` set, captures Python-level stdout and
stderr, scans both with `nexus_lite.phi.phi_scan` and returns the redacted text.

Restrictions are a ``sys.addaudithook`` installed AFTER the control socket is bound (see `_make_hook`). It is a guard
rail, not a sandbox: pure-Python user code can often get around an audit hook (see docs/pyexec.md). The OS sandbox
around the caller is the boundary.

Exit codes of a call (`rc`): 0 ok, 1 error in user code, 3 PHI found in the output, 124 timeout.
"""
from __future__ import annotations

import contextlib
import errno
import json
import os
import select
import signal
import socket
import sys
import threading
import time
import traceback
from typing import Dict, List, Optional, Tuple

from . import phi

SOCK_NAME, PID_NAME = "kernel.sock", "kernel.pid"
EXIT_PHI, EXIT_TIMEOUT = 3, 124
DEFAULT_IDLE, DEFAULT_WALL, DEFAULT_CPU, DEFAULT_MEM_MB, DEFAULT_MAX_OUT, DEFAULT_GRACE = 1800.0, 120.0, 60.0, 4096, 1_000_000, 10.0
_MAX_REQUEST = 1 << 20


def _envf(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "") or default)
    except ValueError:
        return default


def unix_call(path: str, fn):
    """Call ``fn(addr)`` with a unix-socket address for ``path``. sun_path is ~104-108 bytes: a longer path is reached
    through its directory (chdir, call, chdir back) so deep workspaces still work."""
    if len(os.fsencode(path)) < 100:
        return fn(path)
    d, name = os.path.split(path)
    old = os.open(".", os.O_RDONLY)
    try:
        os.chdir(d)
        return fn(name)
    finally:
        os.fchdir(old)
        os.close(old)


# --- restrictions --------------------------------------------------------------------------------------------

_DENY_PREFIX = ("socket.", "subprocess.", "ctypes.", "os.exec", "os.spawn", "os.posix_spawn", "os.fork",
                "os.system", "os.kill", "os.startfile", "pty.", "webbrowser.")
_DENY_IMPORT = {"ctypes", "_ctypes"}
# Read-only roots besides the workspace: interpreter, libraries, a few system files that stdlib/numpy-style packages read.
_STATIC_RO = ("/usr/lib", "/usr/lib64", "/usr/local/lib", "/lib", "/lib64", "/usr/share/zoneinfo", "/etc/localtime",
              "/etc/timezone", "/proc/self", "/proc/cpuinfo", "/proc/meminfo", "/sys/devices/system/cpu", "/dev/null",
              "/dev/urandom", "/dev/random", "/dev/zero")
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
_PATH_READ = {"os.listdir", "os.scandir", "os.chdir"}
_PATH_WRITE = {"os.mkdir", "os.remove", "os.rmdir", "os.chmod", "os.chown", "os.truncate", "os.utime", "os.mkfifo",
               "os.mknod", "os.setxattr", "os.removexattr", "os.chflags", "os.lchown", "os.lchmod"}
_PATH2_WRITE = {"os.rename", "os.link", "os.symlink"}  # (src, dst, ...): both ends


def _inside(real: str, root: str) -> bool:
    return real == root or real.startswith(root.rstrip(os.sep) + os.sep)


def _make_hook(ws: str, extra_ro: List[str]):
    ws = os.path.realpath(ws)
    ro = {os.path.realpath(p) for p in _STATIC_RO}
    ro.update(os.path.realpath(p) for p in (sys.prefix, sys.base_prefix, sys.exec_prefix, sys.base_exec_prefix))
    ro.update(os.path.realpath(p) for p in sys.path if p and os.path.isdir(p))
    ro.update(os.path.realpath(p) for p in extra_ro if p)
    ro_t = tuple(ro)

    def deny(what: str):
        raise PermissionError(f"pyexec: {what} is denied")

    def check(path, write: bool, what: str):
        if isinstance(path, int) or path is None:
            return  # an already-open descriptor
        try:
            real = os.path.realpath(os.fsdecode(path))
        except (TypeError, ValueError):
            deny(what)
        if _inside(real, ws) or (write and real == "/dev/null"):
            return
        if not write and any(_inside(real, r) for r in ro_t):
            return
        deny(f"{what} outside the workspace ({real})")

    def hook(event: str, args: tuple):
        if event == "open":
            flags = args[2] if len(args) > 2 and isinstance(args[2], int) else None
            mode = args[1] if len(args) > 1 and isinstance(args[1], str) else None
            if flags is not None:
                write = bool(flags & _WRITE_FLAGS)
            else:
                write = bool(mode) and any(c in mode for c in "wax+")
            check(args[0], write, "open for write" if write else "open")
        elif event == "import":
            if str(args[0]).split(".")[0] in _DENY_IMPORT:
                raise ImportError(f"pyexec: import of {args[0]} is denied")
        elif event.startswith(_DENY_PREFIX):
            deny(event)
        elif event in _PATH_READ:
            check(args[0], False, event)
        elif event in _PATH_WRITE:
            check(args[0], True, event)
        elif event in _PATH2_WRITE:
            check(args[0], True, event)
            check(args[1], True, event)

    return hook


# --- per-call machinery ----------------------------------------------------------------------------------------

class _Timeout(BaseException):
    """Raised in user code by the wall/cpu timers. BaseException: a user `except Exception` does not swallow it."""


class _Cap:
    """Capped text sink for captured stdout/stderr."""

    def __init__(self, limit: int):
        self.limit, self.size, self.parts, self.truncated = limit, 0, [], False

    def write(self, s):
        s = str(s)
        room = self.limit - self.size
        if room <= 0:
            self.truncated = self.truncated or bool(s)
            return len(s)
        if len(s) > room:
            s, self.truncated = s[:room], True
        self.parts.append(s)
        self.size += len(s)
        return len(s)

    def flush(self):
        pass

    def isatty(self):
        return False

    def getvalue(self) -> str:
        return "".join(self.parts)


class Kernel:
    def __init__(self, ws: str):
        self.ws = os.path.realpath(ws)
        self.dir = os.path.join(self.ws, ".nexus", "pyexec")
        self.sock_path = os.path.join(self.dir, SOCK_NAME)
        self.pid_path = os.path.join(self.dir, PID_NAME)
        self.idle = _envf("NEXUS_PYEXEC_IDLE", DEFAULT_IDLE)
        self.grace = _envf("NEXUS_PYEXEC_GRACE", DEFAULT_GRACE)
        self.max_out = int(_envf("NEXUS_PYEXEC_MAX_OUT", DEFAULT_MAX_OUT))
        self.globals: Dict[str, object] = {}
        self.active = False
        self.reset()

    def reset(self):
        self.globals = {"__name__": "__main__", "__builtins__": __builtins__}

    # -- run -------------------------------------------------------------------------------------------------
    def _on_timer(self, signum, frame):
        if self.active:
            kind = "wall" if signum == signal.SIGALRM else "cpu"
            self.active = False  # one raise per call; the finally block clears the timers
            raise _Timeout(kind)

    def run(self, req: dict, conn_fd: int) -> dict:
        path = str(req.get("path") or "")
        args = [str(a) for a in (req.get("args") or [])]
        wall = float(req.get("wall") or _envf("NEXUS_PYEXEC_WALL", DEFAULT_WALL))
        cpu = float(req.get("cpu") or _envf("NEXUS_PYEXEC_CPU", DEFAULT_CPU))
        out, err = _Cap(self.max_out), _Cap(self.max_out)
        rc = 0
        watchdog = threading.Timer(wall + self.grace, self._hard_kill, [conn_fd, wall])
        watchdog.daemon = True
        watchdog.start()
        self.active = True
        signal.setitimer(signal.ITIMER_REAL, wall)
        signal.setitimer(signal.ITIMER_PROF, cpu)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    with open(path, "rb") as fh:
                        code = compile(fh.read(), path, "exec")
                    sys.argv = [path] + args
                    self.globals["__file__"] = path
                    exec(code, self.globals)
                except _Timeout as t:
                    rc = EXIT_TIMEOUT
                    err.write(f"pyexec: {t.args[0]} time limit exceeded; the call was interrupted (state kept)\n")
                except SystemExit as e:
                    c = e.code
                    if c is None or c == 0:
                        rc = 0
                    elif isinstance(c, int):
                        rc = c
                    else:
                        rc = 1
                        err.write(f"{c}\n")
                except BaseException as e:  # noqa: BLE001 - everything user code raises is reported, not fatal
                    rc = 1
                    tb = e.__traceback__.tb_next if e.__traceback__ else None  # drop this frame
                    err.write("".join(traceback.format_exception(type(e), e, tb)))
        finally:
            self.active = False
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.setitimer(signal.ITIMER_PROF, 0)
            watchdog.cancel()
        notes = ""
        if out.truncated or err.truncated:
            notes = f"pyexec: output truncated at {self.max_out} chars per stream\n"
        return self._finish(out.getvalue(), err.getvalue() + notes, rc,
                            bool(req.get("phi_strict")), req.get("profile"))

    @staticmethod
    def _finish(out: str, err: str, rc: int, strict: bool, profile: Optional[str]) -> dict:
        so, se = phi.phi_scan(out, profile), phi.phi_scan(err, profile)
        n = so.count + se.count
        if not n:
            return {"rc": rc, "stdout": out, "stderr": err, "phi": 0}
        if strict:
            return {"rc": EXIT_PHI, "stdout": "", "stderr": "", "phi": n}
        text = so.text
        if text and not text.endswith("\n"):
            text += "\n"
        return {"rc": EXIT_PHI, "stdout": text + f"[pyexec: PHI redacted {n}]\n", "stderr": se.text, "phi": n}

    def _hard_kill(self, conn_fd: int, wall: float):
        """The call ignored the timers (C code, or user code swallowing the exception): answer, then die. The next
        call starts a fresh kernel (state lost)."""
        msg = (f"pyexec: call exceeded {wall:g}s and could not be interrupted; kernel restarted (state lost)\n")
        with contextlib.suppress(OSError):
            os.write(conn_fd, (json.dumps({"rc": EXIT_TIMEOUT, "stdout": "", "stderr": msg, "phi": 0}) + "\n").encode())
        with contextlib.suppress(OSError):
            os.unlink(self.sock_path)
        os._exit(EXIT_TIMEOUT)

    # -- serving ---------------------------------------------------------------------------------------------
    def handle(self, fd: int) -> bool:
        """Serve one connection; False means the kernel should stop."""
        buf = b""
        deadline = time.monotonic() + 10
        while b"\n" not in buf and len(buf) < _MAX_REQUEST:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                return True
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            buf += chunk
        try:
            req = json.loads(buf.decode("utf-8", "replace"))
            op = req.get("op")
        except (ValueError, AttributeError):
            return self._reply(fd, {"rc": 2, "stdout": "", "stderr": "pyexec: bad request\n", "phi": 0}) or True
        keep = True
        if op == "run":
            resp = self.run(req, fd)
        elif op == "reset":
            self.reset()
            resp = {"rc": 0, "stdout": "pyexec: state reset\n", "stderr": "", "phi": 0}
        elif op == "stop":
            resp, keep = {"rc": 0, "stdout": "pyexec: kernel stopped\n", "stderr": "", "phi": 0}, False
        elif op == "ping":
            resp = {"rc": 0, "stdout": "", "stderr": "", "phi": 0}
        else:
            resp = {"rc": 2, "stdout": "", "stderr": f"pyexec: unknown op {op!r}\n", "phi": 0}
        self._reply(fd, resp)
        return keep

    @staticmethod
    def _reply(fd: int, resp: dict) -> None:
        data = (json.dumps(resp) + "\n").encode()
        with contextlib.suppress(OSError):
            while data:
                data = data[os.write(fd, data):]

    def bind(self) -> socket.socket:
        os.makedirs(self.dir, mode=0o700, exist_ok=True)
        os.chmod(self.dir, 0o700)
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)

        def _bind(addr):
            srv.bind(addr)

        for _ in range(2):
            try:
                unix_call(self.sock_path, _bind)
                break
            except OSError as e:
                if e.errno != errno.EADDRINUSE:
                    raise
                probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                try:
                    unix_call(self.sock_path, probe.connect)
                except OSError:
                    os.unlink(self.sock_path)  # stale socket from a dead kernel
                else:
                    raise SystemExit(0)  # another kernel is alive
                finally:
                    probe.close()
        os.chmod(self.sock_path, 0o600)
        srv.listen(8)
        return srv

    def serve(self) -> None:
        os.chdir(self.ws)
        srv = self.bind()
        with open(self.pid_path, "w") as fh:
            fh.write(str(os.getpid()))
        try:
            import resource
            mem = int(_envf("NEXUS_PYEXEC_MEM_MB", DEFAULT_MEM_MB)) << 20
            if mem > 0:
                soft, hard = resource.getrlimit(resource.RLIMIT_AS)
                resource.setrlimit(resource.RLIMIT_AS, (mem if hard == resource.RLIM_INFINITY else min(mem, hard), hard))
        except (ImportError, ValueError, OSError) as e:
            print(f"pyexec: RLIMIT_AS not set ({e})", file=sys.stderr)
        signal.signal(signal.SIGALRM, self._on_timer)
        signal.signal(signal.SIGPROF, self._on_timer)
        sys.path.append(self.ws)  # workspace modules are importable but never shadow the stdlib
        extra = [p for p in os.environ.get("NEXUS_PYEXEC_READ_ROOTS", "").split(os.pathsep) if p]
        for prof in ("aggressive", "conservative"):
            phi.phi_scan("warm-up 2000-01-01", prof)  # compile the regexes before the hook is on
        sys.addaudithook(_make_hook(self.ws, extra))  # AFTER the control socket is bound
        try:
            while True:
                srv.settimeout(self.idle)
                try:
                    fd, _ = srv._accept()  # raw accept: no socket.__new__ audit event (denied above)
                except socket.timeout:
                    print("pyexec: idle timeout, stopping", file=sys.stderr)
                    break
                except OSError:
                    continue
                # BSD/macOS: the accepted fd inherits O_NONBLOCK from the timed listener, so a reply larger than
                # the socket buffer (~8 KiB) would fail with EAGAIN mid-JSON. Replies are blocking writes.
                os.set_blocking(fd, True)
                try:
                    if not self.handle(fd):
                        break
                finally:
                    with contextlib.suppress(OSError):
                        os.close(fd)
        finally:
            for p in (self.sock_path, self.pid_path):
                with contextlib.suppress(OSError):
                    os.unlink(p)


def main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 1:
        print("usage: python -m nexus_lite.pyexec_kernel <workspace>", file=sys.stderr)
        return 2
    Kernel(argv[0]).serve()
    return 0


if __name__ == "__main__":
    sys.exit(main())
