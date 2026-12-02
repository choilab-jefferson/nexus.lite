#!/usr/bin/env python3
"""Developer tool: record the PUBLIC PTY golden streams in a neutral environment.

    python scripts/record_pty_goldens.py OUTDIR [name ...]     # names: claude codex copilot gemini opencode shell
    python scripts/make_pty_goldens.py expect OUTDIR           # then render the expected output

Each CLI starts in an empty working directory ``/var/tmp/pty-demo/demo`` with a fresh, empty HOME, the plain ``TERM`` and no
model call; its startup screen (and a little typed input) is the fixture. Nothing is edited afterwards, so no
recording ever needs string scrubbing. ``check`` below refuses output that still names the account, the uid, a
UUID or the recording host's paths.
"""
from __future__ import annotations

import fcntl
import getpass
import os
import pty
import re
import select
import shutil
import signal
import struct
import sys
import termios
import time
from pathlib import Path

COLS, ROWS = 120, 40
# name -> (argv, [(seconds, bytes to send)], total seconds)
KEYS = "\x03"
SPECS = {
    "claude": (["claude"], [(7.0, b"\x03"), (9.0, b"\x03")], 12.0),
    "codex": (["codex"], [(6.0, "안녕 hello".encode())], 9.0),
    "copilot": (["copilot"], [(6.0, b"hello")], 9.0),
    "gemini": (["gemini"], [(6.0, b"hello")], 9.0),
    "opencode": (["opencode"], [(6.0, "안녕 hello".encode())], 9.0),
}
SHELL_SCRIPT = [
    (0.5, b"echo hello \xed\x95\x9c\xea\xb8\x80 \xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e\n"),
    (0.5, b"touch a.txt b.py; mkdir sub; ls --color=always\n"),
    (0.5, b"printf '\\033[1;31mred\\033[0m \\033[4munder\\033[0m\\n'\n"),
    (0.8, b"seq 1 120\n"),
    (0.5, b"python3 -c \"print('x'*300)\"\n"),
    (0.5, b"seq 1 200 | less\n"), (0.8, b"q"),
    (0.5, b"seq 1 200 | less\n"), (0.8, b"q"),
    (0.5, b"clear\n"), (0.5, b"echo after-clear\n"), (0.5, b"exit\n"),
]


def check(path: Path) -> None:
    data = path.read_bytes()
    bad = [rb"/tmp/claude", rb"[0-9a-f]{8}-[0-9a-f]{4}-", rb"/home/", rb"@[a-z0-9.-]+\.[a-z]{2,}\b",
           re.escape(getpass.getuser().encode()), rb"(?<![?\d;])%d(?![\d$])" % os.getuid(), rb"nexus", rb"Nexus"]
    for pat in bad:
        m = re.search(pat, data)
        if m:
            raise SystemExit(f"{path.name}: refused, matches {pat!r} near {data[max(0, m.start() - 30):m.end() + 30]!r}")


def record(argv, script, total, out: Path, cwd: str, home: str, env_extra=None) -> None:
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        env = {"HOME": home, "TERM": "xterm-256color", "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "PS1": "demo$ "}
        env.update(env_extra or {})
        os.execvpe(argv[0], argv, env)
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", ROWS, COLS, 0, 0))
    t0 = time.time()
    pending = sorted(script, key=lambda s: s[0])
    with out.open("wb") as fh:
        while time.time() - t0 < total:
            r, _, _ = select.select([fd], [], [], 0.2)
            if r:
                try:
                    d = os.read(fd, 65536)
                except OSError:
                    break
                if not d:
                    break
                fh.write(d)
            if pending and time.time() - t0 >= pending[0][0]:
                os.write(fd, pending.pop(0)[1])
    try:
        os.killpg(pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    os.waitpid(pid, 0)
    time.sleep(0.5)


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    outdir = Path(sys.argv[1])
    outdir.mkdir(parents=True, exist_ok=True)
    names = sys.argv[2:] or [*SPECS, "shell"]
    for name in names:
        tmp = "/var/tmp/pty-demo"  # fixed, neutral, and not under /tmp (codex refuses a temp-dir HOME)
        if True:
            shutil.rmtree(tmp, ignore_errors=True)
            cwd = os.path.join(tmp, "demo")
            home = os.path.join(tmp, "home")
            os.makedirs(cwd)
            os.makedirs(home)
            out = outdir / f"{name}.bin"
            if name == "shell":
                t, steps = 1.0, []
                for dt, b in SHELL_SCRIPT:
                    t += dt
                    steps.append((t, b))
                record(["bash", "--norc", "--noprofile"], steps, t + 1.5, out, cwd, home)
            else:
                argv, steps, total = SPECS[name]
                record(argv, steps, total, out, cwd, home)
            check(out)
            print(name, out.stat().st_size)
    return 0


if __name__ == "__main__":
    sys.exit(main())
