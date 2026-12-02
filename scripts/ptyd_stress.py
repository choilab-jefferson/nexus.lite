"""Bounded stress run for the stdlib PTY server (nexus_lite.pty serve).

Starts N sessions (cat, a slow sh output loop, and one flood session with a client that never reads), cycles
attach / redraw / push / detach clients against all of them for DURATION seconds, and checks that every server's
open-fd count stays the same and its RSS stays flat. Then it ends every session and checks that sockets, servers
and programs are gone. Only touches sessions it creates, in its own socket directory.

usage: python scripts/ptyd_stress.py [--sessions 10] [--duration 60] [--rss-slack-kb 2048]
Prints one JSON summary; exit 0 = pass.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

PKT = struct.Struct("<BB8s")


def pkt(t: int, ln: int = 0, data: bytes = b"") -> bytes:
    return PKT.pack(t, ln, data.ljust(8, b"\0"))


def ws(t: int, rows: int, cols: int, method: int = 0) -> bytes:
    return PKT.pack(t, method, struct.pack("HHHH", rows, cols, 0, 0))


def rss_kb(pid: int) -> int:
    out = subprocess.run(["ps", "-o", "rss=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return int(out) if out.isdigit() else -1


def fd_count(pid: int) -> int:
    if os.path.isdir(f"/proc/{pid}/fd"):
        try:
            return len(os.listdir(f"/proc/{pid}/fd"))
        except OSError:
            return -1
    out = subprocess.run(["lsof", "-n", "-P", "-p", str(pid)], capture_output=True, text=True).stdout
    rows = [ln.split() for ln in out.splitlines()[1:]]
    return sum(1 for r in rows if len(r) > 3 and r[3][:1].isdigit())  # numbered descriptors only


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    st = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(st) and not st.startswith("Z")


def cycle(sock: str, rng: random.Random, push: bytes) -> int:
    """One client: attach, redraw at a random size, push, read briefly, detach. Returns bytes received."""
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.02)
    got = 0
    try:
        s.connect(sock)
        s.sendall(pkt(1))
        s.sendall(ws(4, rng.randint(20, 60), rng.randint(60, 200), 3))
        for i in range(0, len(push), 8):
            s.sendall(pkt(0, len(push[i:i + 8]), push[i:i + 8]))
        end = time.monotonic() + 0.05
        while time.monotonic() < end:
            try:
                b = s.recv(65536)
                if not b:
                    break
                got += len(b)
            except socket.timeout:
                pass
        if rng.random() < 0.5:
            s.sendall(pkt(2))  # explicit detach; otherwise just disconnect
    finally:
        s.close()
    return got


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sessions", type=int, default=10)
    ap.add_argument("--duration", type=float, default=60.0)
    ap.add_argument("--warmup", type=float, default=5.0)
    ap.add_argument("--rss-slack-kb", type=int, default=2048)
    a = ap.parse_args()
    rng = random.Random(7)
    d = tempfile.mkdtemp(prefix="ptyds-", dir="/tmp")
    sessions = []  # dicts: sock, kind, master
    progs = {
        "cat": ["/bin/cat"],
        "loop": ["/bin/sh", "-c", 'i=0; while :; do echo "line $i"; i=$((i+1)); sleep 0.01; done'],
        "flood": ["/bin/sh", "-c", 'while :; do echo "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx"; done'],
    }
    kinds = ["flood"] + ["cat", "loop"] * a.sessions
    result = {"sessions": a.sessions, "duration_s": a.duration, "sock_dir": d}
    stuck = []
    try:
        for i in range(a.sessions):
            kind = kinds[i]
            sock = os.path.join(d, f"s{i}.sock")
            p = subprocess.run([sys.executable, "-m", "nexus_lite.pty", "serve", "-r", "winch", sock, "--", *progs[kind]],
                               capture_output=True, text=True, timeout=20)
            if p.returncode != 0:
                raise RuntimeError(f"launch {sock}: {p.stderr}")
            master = int(open(sock + ".pid").read())
            sessions.append({"sock": sock, "kind": kind, "master": master})
        for s in sessions:  # a client that attaches and never reads (backpressure / hard cap path)
            if s["kind"] == "flood":
                c = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                c.connect(s["sock"])
                c.sendall(pkt(1))
                stuck.append(c)
        cycles = received = 0
        t0 = time.monotonic()
        baseline = None
        while time.monotonic() - t0 < a.duration:
            if baseline is None and time.monotonic() - t0 >= a.warmup:
                baseline = {s["sock"]: (fd_count(s["master"]), rss_kb(s["master"])) for s in sessions}
            for s in sessions:
                received += cycle(s["sock"], rng, b"hello world %d\n" % cycles)
                cycles += 1
        final = {s["sock"]: (fd_count(s["master"]), rss_kb(s["master"])) for s in sessions}
        per = []
        ok = True
        for s in sessions:
            (fd0, r0), (fd1, r1) = baseline[s["sock"]], final[s["sock"]]
            good = fd1 <= fd0 and r1 - r0 <= a.rss_slack_kb and alive(s["master"])  # flood: stuck client dropped
            ok &= good
            per.append({"kind": s["kind"], "fd": [fd0, fd1], "rss_kb": [r0, r1], "ok": good})
        flood_stuck_dropped = None
        for c in stuck:  # the never-reading client: disconnected at the server's hard cap, server still serving
            c.settimeout(0.5)
            try:
                total = 0
                while True:
                    b = c.recv(1 << 20)
                    if not b:
                        flood_stuck_dropped = True
                        break
                    total += len(b)
                    if total > (64 << 20):
                        flood_stuck_dropped = False
                        break
            except socket.timeout:
                flood_stuck_dropped = False
            c.close()
        result.update({"cycles": cycles, "bytes_received": received, "per_session": per,
                       "stuck_client_dropped": flood_stuck_dropped})
        # teardown: SIGTERM each server; its program group must go too
        groups = {}
        for s in sessions:
            out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
            groups[s["sock"]] = [int(x.split()[0]) for x in out.splitlines() if x.split()[1] == str(s["master"])]
            os.kill(s["master"], signal.SIGTERM)
        time.sleep(2.0)
        leftover = [s["sock"] for s in sessions if os.path.exists(s["sock"]) or alive(s["master"])]
        leftover_prog = [p for ps in groups.values() for p in ps if alive(p)]
        result.update({"leftover_sessions": leftover, "leftover_programs": leftover_prog})
        ok &= not leftover and not leftover_prog
        result["pass"] = bool(ok)
    finally:
        for c in stuck:
            c.close()
        for s in sessions:
            if alive(s["master"]):
                os.kill(s["master"], signal.SIGKILL)
        shutil.rmtree(d, ignore_errors=True)
    print(json.dumps(result, indent=1))
    return 0 if result.get("pass") else 1


if __name__ == "__main__":
    sys.exit(main())
