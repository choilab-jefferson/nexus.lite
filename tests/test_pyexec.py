"""nexus-lite pyexec: persistent restricted Python kernel with PHI-scanned output.

Everything runs through the real CLI in subprocesses, so the detached kernel, its socket and the audit hook are the
real ones. The audit hook is a guard rail; these tests check the guard rail, not a security boundary."""
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from nexus_lite.phi import phi_scan

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "w"
    d.mkdir()
    yield d
    run(d, "--stop")


def _env(extra=None):
    env = {k: v for k, v in os.environ.items() if not k.startswith("NEXUS_PYEXEC_")}
    env["PYTHONPATH"] = str(REPO) + os.pathsep + env.get("PYTHONPATH", "")
    env["NEXUS_PYEXEC_IDLE"] = "120"
    env.update(extra or {})
    return env


def run(ws, *args, env=None, **kw):
    return subprocess.run([sys.executable, "-m", "nexus_lite.cli", "pyexec", *args], cwd=str(ws), env=_env(env),
                          capture_output=True, text=True, timeout=60, **kw)


def script(ws, name, body):
    p = ws / name
    p.write_text(textwrap.dedent(body))
    return str(p)


def kernel_pid(ws):
    return int((ws / ".nexus" / "pyexec" / "kernel.pid").read_text())


def alive(pid):
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def wait_dead(pid, timeout=15):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not alive(pid):
            return True
        time.sleep(0.1)
    return False


def test_state_persists_across_calls_and_argv(ws):
    a = script(ws, "a.py", "x = 41\nimport sys\nprint('argv', sys.argv[1:])\n")
    b = script(ws, "b.py", "x += 1\nprint('x', x)\n")
    r1 = run(ws, a, "one", "--two")
    assert r1.returncode == 0 and "argv ['one', '--two']" in r1.stdout, r1
    r2 = run(ws, b)
    assert r2.returncode == 0 and r2.stdout == "x 42\n", r2
    assert kernel_pid(ws) > 0


def test_reset_clears_state_and_stop_stops(ws):
    run(ws, script(ws, "a.py", "keep = 1\n"))
    pid = kernel_pid(ws)
    probe = script(ws, "p.py", "print('keep' in globals())\n")
    assert run(ws, probe).stdout == "True\n"
    assert run(ws, "--reset").returncode == 0
    assert run(ws, probe).stdout == "False\n"
    assert kernel_pid(ws) == pid  # reset keeps the kernel
    assert run(ws, "--stop").returncode == 0
    assert wait_dead(pid)
    assert not (ws / ".nexus" / "pyexec" / "kernel.sock").exists()
    assert "no kernel" in run(ws, "--reset").stdout


def test_script_exception_traceback_exit_1(ws):
    r = run(ws, script(ws, "e.py", "def f():\n    raise ValueError('boom')\nf()\n"))
    assert r.returncode == 1
    assert "ValueError: boom" in r.stderr and "e.py" in r.stderr and "pyexec_kernel" not in r.stderr
    assert run(ws, script(ws, "ok.py", "print(1)\n")).stdout == "1\n"  # kernel still serves


def test_large_output_round_trips(ws):
    # a reply larger than the macOS socket buffer (~8 KiB) must arrive whole (accepted fds inherited O_NONBLOCK)
    r = run(ws, "--phi-profile", "conservative", script(ws, "big.py", "print('ab' * 10000)\n"))
    assert r.returncode == 0, r
    assert r.stdout == "ab" * 10000 + "\n"


def test_sys_exit_code(ws):
    assert run(ws, script(ws, "x.py", "import sys\nsys.exit(7)\n")).returncode == 7


DENIED = """
    import os, socket, subprocess, sys
    results = {}
    def attempt(name, fn):
        try:
            fn()
            results[name] = "ALLOWED"
        except (PermissionError, ImportError) as e:
            results[name] = "denied"
    def imp_ctypes():
        import ctypes
    attempt("subprocess.run", lambda: subprocess.run(["true"]))
    attempt("subprocess.Popen", lambda: subprocess.Popen(["true"]))
    attempt("os.system", lambda: os.system("true"))
    attempt("os.execv", lambda: os.execv("/bin/true", ["true"]))
    attempt("os.fork", lambda: os.fork())
    attempt("os.posix_spawn", lambda: os.posix_spawn("/bin/true", ["true"], {}))
    attempt("os.spawnl", lambda: os.spawnl(os.P_WAIT, "/bin/true", "true"))
    attempt("socket.new", lambda: socket.socket())
    attempt("socket.unix", lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM))
    attempt("socket.connect", lambda: socket.create_connection(("127.0.0.1", 9), timeout=1))
    attempt("socket.getaddrinfo", lambda: socket.getaddrinfo("localhost", 80))
    attempt("ctypes", imp_ctypes)
    attempt("os.kill", lambda: os.kill(os.getpid(), 0))
    for k in sorted(results):
        print(k, results[k])
"""


def test_each_denied_operation_raises(ws):
    r = run(ws, script(ws, "d.py", DENIED))
    assert r.returncode == 0, r
    lines = dict(l.split() for l in r.stdout.splitlines())
    assert len(lines) == 13, r.stdout
    assert set(lines.values()) == {"denied"}, lines


def test_open_confined_to_workspace(ws, tmp_path):
    outside = tmp_path / "secret.txt"
    outside.write_text("top secret")
    (ws / "data.txt").write_text("inside")
    (ws / "link.txt").symlink_to(outside)
    body = f"""
        import os
        def attempt(label, fn):
            try:
                print(label, fn())
            except PermissionError:
                print(label, "denied")
        attempt("read-in", lambda: open("data.txt").read())
        attempt("write-in", lambda: open("out.txt", "w").write("hi"))
        attempt("read-in-after", lambda: open("out.txt").read())
        attempt("read-out", lambda: open({str(outside)!r}).read())
        attempt("write-out", lambda: open({str(tmp_path / "new.txt")!r}, "w").write("x"))
        attempt("symlink-out", lambda: open("link.txt").read())
        attempt("dotdot", lambda: open("../secret.txt").read())
        attempt("etc", lambda: open("/etc/passwd").read())
        attempt("listdir-out", lambda: os.listdir({str(tmp_path)!r}))
        attempt("listdir-in", lambda: sorted(os.listdir("."))[:1] and "ok")
        attempt("mkdir-out", lambda: os.mkdir({str(tmp_path / "d")!r}))
        attempt("import-stdlib", lambda: __import__("decimal").Decimal(1))
    """
    r = run(ws, script(ws, "o.py", body))
    assert r.returncode == 0, r
    got = dict(l.split(" ", 1) for l in r.stdout.splitlines())
    assert got["read-in"] == "inside" and got["write-in"] == "2" and got["read-in-after"] == "hi"
    for k in ("read-out", "write-out", "symlink-out", "dotdot", "etc", "listdir-out", "mkdir-out"):
        assert got[k] == "denied", (k, got)
    assert got["listdir-in"] == "ok" and got["import-stdlib"] == "1"
    assert not (tmp_path / "new.txt").exists() and not (tmp_path / "d").exists()


def test_script_outside_workspace_refused(ws, tmp_path):
    other = tmp_path / "other.py"
    other.write_text("print('hi')\n")
    r = run(ws, str(other))
    assert r.returncode == 1 and "denied" in r.stderr


def test_kernel_env_is_scrubbed(ws):
    r = run(ws, script(ws, "env.py", "import os\nprint(os.environ.get('SECRET_TOKEN', 'none'))\n"),
            env={"SECRET_TOKEN": "hunter2"})
    assert r.stdout == "none\n", r


def test_phi_redacted_exit_3(ws):
    r = run(ws, script(ws, "p.py", "print('ok line')\nprint('patient ssn 123-45-6789')\n"))
    assert r.returncode == 3
    assert "123-45-6789" not in r.stdout + r.stderr
    assert "[REDACTED:SSN]" in r.stdout and "ok line" in r.stdout
    assert r.stdout.rstrip().endswith("[pyexec: PHI redacted 1]")


def test_phi_in_stderr_and_traceback_scanned(ws):
    r = run(ws, script(ws, "p.py", "raise ValueError('SSN 123-45-6789')\n"))
    assert r.returncode == 3
    assert "123-45-6789" not in r.stdout + r.stderr and "[REDACTED:SSN]" in r.stderr


def test_phi_strict_prints_nothing(ws):
    r = run(ws, "--phi-strict", script(ws, "p.py", "print('call 215-555-0100 or a@b.org')\nimport sys\nsys.stderr.write('x')\n"))
    assert r.returncode == 3 and r.stdout == "" and r.stderr == ""
    clean = run(ws, "--phi-strict", script(ws, "c.py", "print('fine')\n"))
    assert clean.returncode == 0 and clean.stdout == "fine\n"


def test_phi_scan_kinds_and_profiles():
    s = "SSN 123-45-6789 mail a@b.org phone (215) 555-0100 seen 01/02/1950 Patient: Jane Doe MRN: AB123456 acct 12345678"
    # aggressive is an explicit opt-in: it still has the number-heavy rules (DATE, RECORD_ID, ID)
    res = phi_scan(s, "aggressive")
    assert {"SSN", "EMAIL", "PHONE", "DATE", "NAME", "RECORD_ID", "ID"} <= set(res.kinds)
    assert "123-45-6789" not in res.text and "Jane" not in res.text
    # the default (light last wall) catches the certain identifiers and leaves bare numbers and dates alone
    dflt = phi_scan(s)
    assert {"SSN", "EMAIL", "PHONE", "NAME"} <= set(dflt.kinds) and not {"DATE", "RECORD_ID", "ID"} & set(dflt.kinds)
    assert "12345678" in dflt.text and "01/02/1950" in dflt.text
    assert phi_scan("count 12345678 rows", "conservative").count == 0
    assert phi_scan("count 12345678 rows").count == 0
    assert phi_scan("count 12345678 rows", "aggressive").count == 1
    assert phi_scan("nothing here, 3.14 and 42").count == 0


def test_idle_timeout_stops_kernel(ws):
    a = script(ws, "a.py", "v = 1\n")
    run(ws, a, env={"NEXUS_PYEXEC_IDLE": "1.5"})
    pid = kernel_pid(ws)
    assert wait_dead(pid, 15)
    assert not (ws / ".nexus" / "pyexec" / "kernel.sock").exists()
    r = run(ws, script(ws, "p.py", "print('v' in globals())\n"), env={"NEXUS_PYEXEC_IDLE": "1.5"})
    assert r.stdout == "False\n" and kernel_pid(ws) != pid  # a fresh kernel, state gone


def test_wall_timeout_keeps_kernel_and_state(ws):
    run(ws, script(ws, "a.py", "keep = 5\n"))
    pid = kernel_pid(ws)
    spin = script(ws, "spin.py", "while True:\n    pass\n")
    r = run(ws, "--timeout", "1", spin)
    assert r.returncode == 124 and "time limit" in r.stderr
    r = run(ws, "--timeout", "1", script(ws, "sl.py", "import time\ntime.sleep(60)\n"))
    assert r.returncode == 124
    r = run(ws, script(ws, "p.py", "print(keep)\n"))
    assert r.stdout == "5\n" and kernel_pid(ws) == pid


def test_cpu_timeout(ws):
    r = run(ws, "--cpu-timeout", "1", "--timeout", "30", script(ws, "spin.py", "while True:\n    pass\n"))
    assert r.returncode == 124 and "cpu" in r.stderr


def test_uninterruptible_call_restarts_kernel(ws):
    run(ws, script(ws, "a.py", "keep = 5\n"))
    pid = kernel_pid(ws)
    stubborn = script(ws, "s.py", "while True:\n    try:\n        while True:\n            pass\n    except BaseException:\n        pass\n")
    r = run(ws, "--timeout", "1", stubborn, env={"NEXUS_PYEXEC_GRACE": "1"})
    assert r.returncode == 124 and "restarted" in r.stderr
    assert wait_dead(pid)
    r = run(ws, script(ws, "p.py", "print('keep' in globals())\n"))
    assert r.stdout == "False\n" and kernel_pid(ws) != pid


def test_memory_limit_raises_memoryerror(ws):
    r = run(ws, script(ws, "m.py", "try:\n    b = bytearray(3 << 30)\n    print('allocated')\nexcept MemoryError:\n    print('MemoryError')\n"),
            env={"NEXUS_PYEXEC_MEM_MB": "1500"})
    assert r.stdout == "MemoryError\n", r


def test_output_is_capped(ws):
    r = run(ws, script(ws, "big.py", "print('a' * 5000)\n"), env={"NEXUS_PYEXEC_MAX_OUT": "100"})
    assert len(r.stdout) == 100 and "truncated" in r.stderr


def test_kernel_survives_client_process_group_kill(ws):
    """loom kills the caller's whole process group when a call ends; the kernel must not be in it."""
    a = script(ws, "a.py", "survivor = 'alive'\n")
    client = subprocess.Popen([sys.executable, "-m", "nexus_lite.cli", "pyexec", a], cwd=str(ws), env=_env(),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
    client.communicate(timeout=60)
    pid = kernel_pid(ws)
    assert os.getpgid(pid) != client.pid and os.getsid(pid) != os.getsid(0)
    with pytest.raises(ProcessLookupError):
        os.killpg(client.pid, signal.SIGKILL)  # the group is already gone; a loom-style sweep finds nothing
    # and kill a live group containing a fresh client's shell parent, as a sweep would
    sh = subprocess.Popen(["sh", "-c", f"{sys.executable} -m nexus_lite.cli pyexec {a}; sleep 30"], cwd=str(ws),
                          env=_env(), stdout=subprocess.DEVNULL, start_new_session=True)
    time.sleep(1.5)
    os.killpg(sh.pid, signal.SIGKILL)
    sh.wait()
    assert alive(pid)
    r = run(ws, script(ws, "p.py", "print(survivor)\n"))
    assert r.stdout == "alive\n" and kernel_pid(ws) == pid


def test_concurrent_first_calls_start_one_kernel(ws):
    a = script(ws, "a.py", "print('hi')\n")
    procs = [subprocess.Popen([sys.executable, "-m", "nexus_lite.cli", "pyexec", a], cwd=str(ws), env=_env(),
                              stdout=subprocess.PIPE, text=True) for _ in range(4)]
    outs = [p.communicate(timeout=60)[0] for p in procs]
    assert outs == ["hi\n"] * 4 and all(p.returncode == 0 for p in procs)


def test_usage_without_file(ws):
    assert run(ws).returncode == 2
