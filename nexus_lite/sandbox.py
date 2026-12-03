"""`nexus-lite sandbox run [--net none|host] [--rw DIR] [--hide DIR] -- CMD`: OS-level confinement for a command.

Backends: bubblewrap (`bwrap`, Linux) and `sandbox-exec` (macOS). The workspace (cwd) and `--rw` dirs are
writable, everything else is read-only, secret dirs/files are hidden (hiding always wins), the environment is cleared,
/tmp and /run are fresh tmpfs mounts (host unix sockets under them are not reachable; binaries there must live in
the workspace or an `--rw` dir), and the network is cut with `--net none`.
Not covered: unix sockets under non-hidden HOME paths (e.g. ~/.cache/keyring-*) stay reachable, and with `--net host`
abstract unix sockets (shared network namespace) stay reachable; add such paths with `--hide` when that matters.
A writable dir that is `/` or equals/contains /tmp, /run or $XDG_RUNTIME_DIR is refused (it would re-expose them).
A missing or unusable backend is an error (exit 78); the command is never run unsandboxed.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Mapping, Optional, Sequence

EXIT_CONFIG = 78
NET_MODES = ("none", "host")
# Environment forwarded into the sandbox; everything else is dropped (bwrap --clearenv / `env -i`) unless named
# with `--env KEY`. The session-socket variables below are never forwarded, even when named.
SAFE_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TZ", "USER")
NEVER_ENV = frozenset({"XDG_RUNTIME_DIR", "SSH_AUTH_SOCK", "DBUS_SESSION_BUS_ADDRESS"})


class SandboxError(RuntimeError):
    """No usable sandbox backend (or invalid request). Never fall back to an unsandboxed run."""


def default_hidden() -> List[str]:
    """Credential dirs/files hidden by default (existing ones only), plus $NEXUS_SECRETS_DIR entries."""
    home = Path.home()
    cands = [home / ".ssh", home / ".gnupg", home / ".aws", home / ".config" / "gcloud",
             home / ".config" / "nexus-lite", home / ".nexus-lite", home / ".netrc", home / ".git-credentials",
             home / ".kube", home / ".docker", home / ".config" / "gh", home / ".config" / "glab-cli"]
    cands += [Path(p) for p in os.environ.get("NEXUS_SECRETS_DIR", "").split(os.pathsep) if p]
    return [str(p) for p in cands if p.exists()]


def sandbox_env(env: Optional[Mapping[str, str]] = None, extra: Iterable[str] = ()) -> Dict[str, str]:
    """The environment a sandboxed command sees: SAFE_ENV plus the `extra` names, minus NEVER_ENV."""
    src = os.environ if env is None else env
    names = (set(SAFE_ENV) | set(extra)) - NEVER_ENV
    return {k: v for k, v in src.items() if k in names}


def detect_backend() -> str:
    """Return 'bwrap' or 'sandbox-exec' for this OS, or raise SandboxError with an actionable message."""
    if sys.platform == "darwin":
        if shutil.which("sandbox-exec"):
            return "sandbox-exec"
        raise SandboxError("sandbox backend missing: sandbox-exec not found on PATH")
    if sys.platform.startswith("linux"):
        if shutil.which("bwrap"):
            return "bwrap"
        raise SandboxError("sandbox backend missing: bubblewrap (`bwrap`) not found on PATH; "
                           "install it (e.g. apt install bubblewrap)")
    raise SandboxError(f"no sandbox backend for platform {sys.platform}")


def _abs(p: "str | os.PathLike[str]") -> str:
    return os.path.realpath(os.path.expanduser(str(p)))


def _inside(p: str, parent: str) -> bool:
    return p == parent or p.startswith(parent.rstrip("/") + "/")


def _check_writable(binds: Sequence[str], runtime: str = "") -> None:
    """Fail closed: a writable bind of `/`, or of a dir equal to/containing /tmp, /run or the runtime dir, would
    re-expose host sockets (bwrap applies the tmpfs first) or make the whole host writable."""
    guarded = ["/tmp", "/run"] + ([runtime] if runtime else [])
    for d in binds:
        if d == "/" or any(_inside(r, d) for r in guarded):
            raise SandboxError(f"writable dir {d} is / or contains /tmp, /run or the runtime dir; refusing")


def bwrap_argv(cmd: Sequence[str], workspace: str, net: str = "none", rw: Sequence[str] = (),
               hide: Optional[Sequence[str]] = None, bwrap: str = "bwrap",
               env: Optional[Mapping[str, str]] = None, env_extra: Iterable[str] = ()) -> List[str]:
    """bwrap applies mounts in argv order: tmpfs over /tmp,/run first, then the rw binds, then the hides, so a
    hidden credential path always wins, even when the workspace is a parent of it (e.g. cwd=$HOME)."""
    hidden = [_abs(h) for h in (default_hidden() if hide is None else hide)]
    binds = [_abs(d) for d in [workspace, *rw]]
    for d in binds:
        if any(_inside(d, h) for h in hidden):
            raise SandboxError(f"writable dir {d} is inside a hidden path; refusing (hiding always wins)")
    # /tmp and /run hold unix sockets (dbus, docker, ssh-agent); an inherited XDG_RUNTIME_DIR outside /run too
    runtime = _abs(os.environ["XDG_RUNTIME_DIR"]) if os.environ.get("XDG_RUNTIME_DIR") else ""
    _check_writable(binds, runtime)
    a = [bwrap, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
         "--unshare-pid", "--unshare-ipc", "--die-with-parent", "--new-session", "--clearenv"]
    if net == "none":
        a.append("--unshare-net")
    for t in ["/tmp", "/run"] + ([runtime] if runtime and not _inside(runtime, "/run") and runtime != "/" else []):
        a += ["--tmpfs", t]
    for d in binds:
        a += ["--bind", d, d]
    for h in hidden:
        a += ["--ro-bind", "/dev/null", h] if os.path.isfile(h) else ["--tmpfs", h]
    for k, v in sandbox_env(env, env_extra).items():
        a += ["--setenv", k, v]
    return a + ["--chdir", _abs(workspace), "--", *cmd]


def sbpl_profile(workspace: str, net: str = "none", rw: Sequence[str] = (),
                 hide: Optional[Sequence[str]] = None) -> str:
    q = lambda p: '"' + _abs(p).replace("\\", "\\\\").replace('"', '\\"') + '"'
    lines = ["(version 1)", "(allow default)", "(deny file-write*)"]
    allowed = [workspace, *rw]
    _check_writable([_abs(p) for p in allowed])
    lines.append("(allow file-write* " + " ".join(f"(subpath {q(p)})" for p in allowed)
                 + ' (literal "/dev/null") (literal "/dev/tty"))')
    for h in (default_hidden() if hide is None else hide):
        lines.append(f"(deny file-read* file-write* (subpath {q(h)}))")
    if net == "none":
        lines.append("(deny network*)")
    return "\n".join(lines) + "\n"


def wrap_argv(cmd: Sequence[str], workspace: Optional[str] = None, net: str = "none",
              rw: Sequence[str] = (), hide: Optional[Sequence[str]] = None,
              backend: Optional[str] = None, env: Optional[Mapping[str, str]] = None,
              env_extra: Iterable[str] = ()) -> List[str]:
    """The full argv that runs `cmd` confined, with a cleared environment (`sandbox_env`: SAFE_ENV, `env_extra`
    names, minus NEVER_ENV, taken from `env` or os.environ). Raises SandboxError when no backend is available."""
    if net not in NET_MODES:
        raise SandboxError(f"--net must be one of {NET_MODES}, got {net!r}")
    if not cmd:
        raise SandboxError("no command given")
    backend = backend or detect_backend()
    ws = workspace or os.getcwd()
    if backend == "bwrap":
        if not shutil.which("bwrap"):
            raise SandboxError("sandbox backend missing: bubblewrap (`bwrap`) not found on PATH")
        return bwrap_argv(cmd, ws, net, rw, hide, shutil.which("bwrap"), env, env_extra)
    if backend == "sandbox-exec":
        if not shutil.which("sandbox-exec"):
            raise SandboxError("sandbox backend missing: sandbox-exec not found on PATH")
        if "=" in cmd[0]:  # `env` would parse it as a VAR=value assignment, not the program
            raise SandboxError(f"command name {cmd[0]!r} contains '='; refusing")
        clean = [f"{k}={v}" for k, v in sandbox_env(env, env_extra).items()]
        return ["sandbox-exec", "-p", sbpl_profile(ws, net, rw, hide), "/usr/bin/env", "-i", "--", *clean, *cmd]
    raise SandboxError(f"unknown sandbox backend {backend!r}")


def cli_main(argv: Optional[List[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    p = argparse.ArgumentParser(prog="nexus-lite sandbox")
    sub = p.add_subparsers(dest="verb", required=True)
    r = sub.add_parser("run", help="run CMD confined: workspace rw, rest ro, secrets hidden, env cleared")
    r.add_argument("--net", choices=NET_MODES, default="none", help="network: none (default) or host")
    r.add_argument("--rw", action="append", default=[], metavar="DIR", help="extra writable directory (repeatable)")
    r.add_argument("--hide", action="append", default=None, metavar="DIR",
                   help="directory to hide (repeatable; replaces the default secret dirs)")
    r.add_argument("--env", action="append", default=[], metavar="KEY",
                   help=f"pass this environment variable through (repeatable; default only {', '.join(SAFE_ENV)})")
    r.add_argument("--workspace", default=None, help="writable workspace (default: cwd)")
    r.add_argument("cmd", nargs=argparse.REMAINDER, help="-- CMD [ARGS...]")
    sub.add_parser("check", help="print the backend and exit 0 when one is available")
    args = p.parse_args(argv)
    try:
        if args.verb == "check":
            print(detect_backend())
            return 0
        cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
        full = wrap_argv(cmd, args.workspace, args.net, args.rw, args.hide, env_extra=args.env)
    except SandboxError as e:
        print(f"nexus-lite sandbox: {e}", file=sys.stderr)
        return EXIT_CONFIG
    try:
        return subprocess.run(full).returncode
    except OSError as e:
        print(f"nexus-lite sandbox: cannot start backend: {e}", file=sys.stderr)
        return EXIT_CONFIG
