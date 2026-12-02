"""The macOS (Darwin) branch of the job engine, exercised on any host: ``sys.platform`` is monkeypatched to
"darwin" and the ``ps`` / ``sysctl`` output is a fixture string (captured from macOS), so no /proc read may be needed.
The real-macOS check is ``scripts/macos_job_smoke.sh``."""
import os
import shutil
import signal
import subprocess
import sys
import time

import pytest

from nexus_lite import jobs, jobs_mem

# `ps -axo pid=,ppid=,pgid=,stat=,lstart=` as macOS prints it (day-of-month padded with two spaces)
PS_TABLE = """\
    1     0     1 Ss   Mon Nov  2 08:00:01 2026
 4000   900  4000 Ss   Tue Nov  3 10:00:00 2026
 4001  4000  4000 S    Tue Nov  3 10:00:01 2026
 4002  4001  4000 S    Tue Nov  3 10:00:02 2026
 4003  4000  4003 Ss   Tue Nov  3 10:00:03 2026
 4004  4003  4003 S    Tue Nov  3 10:00:04 2026
 5000     1  5000 Ss   Tue Nov  3 11:00:00 2026
"""


@pytest.fixture
def darwin(monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")


def _fake_run(table):
    """A jobs._run replacement answering the ps / sysctl calls the Darwin branch makes."""
    def run(argv, env=None):
        key = " ".join(argv)
        for needle, out in table.items():
            if needle in key:
                return out
        return ""
    return run


def test_pid_start_uses_ps_lstart_not_proc(darwin, monkeypatch):
    monkeypatch.setattr(jobs, "_run", _fake_run({"lstart=": "Tue Nov  3 10:00:00 2026"}))
    assert jobs.pid_start(os.getpid()) == "Tue Nov 3 10:00:00 2026"  # whitespace-normalised; the pid has a /proc entry


def test_pid_start_unreadable_is_empty(darwin, monkeypatch):
    monkeypatch.setattr(jobs, "_run", _fake_run({}))
    assert jobs.pid_start(os.getpid()) == ""


def test_proc_state_and_zombie_from_ps(darwin, monkeypatch):
    monkeypatch.setattr(os, "kill", lambda pid, sig: None)
    monkeypatch.setattr(jobs, "_run", _fake_run({"stat=": "Ss"}))
    assert jobs._proc_state(4000) == "S" and jobs.pid_alive(4000)
    monkeypatch.setattr(jobs, "_run", _fake_run({"stat=": "Z+"}))
    assert jobs._proc_state(4000) == "Z" and not jobs.pid_alive(4000)


def test_boot_id_from_sysctl(darwin, monkeypatch):
    monkeypatch.setattr(jobs, "_run", _fake_run(
        {"kern.boottime": "{ sec = 1790000000, usec = 123456 } Tue Nov  3 07:33:20 2026"}))
    assert jobs.boot_id() == "1790000000"


def test_boot_id_tolerates_clock_adjustment():
    assert jobs._same_boot("1790000000", "1790000000")
    assert jobs._same_boot("1790000000", "1790000002")       # kern.boottime moved by an NTP step
    assert not jobs._same_boot("1790000000", "1790009999")   # another boot
    uuid_a, uuid_b = "boot-id-aaaa", "boot-id-bbbb"
    assert jobs._same_boot(uuid_a, uuid_a) and not jobs._same_boot(uuid_a, uuid_b)  # Linux ids stay exact


def _run_dir(tmp_path, pid, start, boot):
    d = tmp_path / "jobs" / "j"
    d.mkdir(parents=True)
    for f, v in (("pid", pid), ("pgid", pid), ("pidstart", start), ("boot_id", boot), ("started", "1.0")):
        (d / f).write_text(str(v))
    (d / "meta.json").write_text("{}")
    return tmp_path / "jobs"


@pytest.mark.parametrize("now_boot,state", [("1790000003", jobs.RUNNING), ("1790009999", jobs.GONE)])
def test_status_identity_on_darwin(darwin, monkeypatch, tmp_path, now_boot, state):
    root = _run_dir(tmp_path, os.getpid(), "Tue Nov 3 10:00:00 2026", "1790000000")
    monkeypatch.setattr(jobs, "pid_start", lambda pid: "Tue Nov 3 10:00:00 2026")
    monkeypatch.setattr(jobs, "boot_id", lambda: now_boot)
    monkeypatch.setattr(jobs, "_proc_state", lambda pid: "S")
    assert jobs.status("j", root=root).state == state


def test_status_pid_reuse_is_gone_on_darwin(darwin, monkeypatch, tmp_path):
    root = _run_dir(tmp_path, os.getpid(), "Tue Nov 3 10:00:00 2026", "1790000000")
    monkeypatch.setattr(jobs, "pid_start", lambda pid: "Wed Nov 4 09:00:00 2026")  # another process, same pid
    monkeypatch.setattr(jobs, "boot_id", lambda: "1790000000")
    monkeypatch.setattr(jobs, "_proc_state", lambda pid: "S")
    st = jobs.status("j", root=root)
    assert st.state == jobs.GONE and "reused" in st.detail


def test_ps_table_parses_the_fixture(monkeypatch):
    monkeypatch.setattr(jobs, "_run", _fake_run({"pid=,ppid=,pgid=,stat=,lstart=": PS_TABLE.strip()}))
    t = jobs._ps_table()
    assert len(t) == 7
    assert t[2] == {"pid": 4001, "ppid": 4000, "pgid": 4000, "state": "S", "start": "Tue Nov 3 10:00:01 2026"}


def test_descendants_include_children_that_left_the_group(monkeypatch):
    monkeypatch.setattr(jobs, "_run", _fake_run({"pid=,ppid=,pgid=,stat=,lstart=": PS_TABLE.strip()}))
    kids = {r["pid"] for r in jobs._descendants(4000, jobs._ps_table())}
    assert kids == {4001, 4002, 4003, 4004}  # 4003/4004 are in their own group (setsid); 5000 is unrelated


@pytest.mark.skipif(not shutil.which("ps"), reason="no ps")
def test_ps_table_flags_work_with_the_real_ps():
    me = {r["pid"]: r for r in jobs._ps_table()}.get(os.getpid())
    assert me and me["ppid"] == os.getppid() and me["pgid"] == os.getpgid(0) and me["start"]


def test_stop_ends_the_tree_on_darwin(darwin, monkeypatch, tmp_path):
    root = _run_dir(tmp_path, 4000, "Tue Nov 3 10:00:00 2026", "1790000000")
    sent = []
    monkeypatch.setattr(jobs, "status", lambda name, root=None: jobs.Status(name=name, state=jobs.RUNNING))
    monkeypatch.setattr(jobs, "_run", _fake_run({"pid=,ppid=,pgid=,stat=,lstart=": PS_TABLE.strip()}))
    starts = {4003: "Tue Nov 3 10:00:03 2026", 4004: "Wed Nov 4 12:00:00 2026"}  # 4004's pid was reused
    monkeypatch.setattr(jobs, "pid_start", lambda pid: starts.get(pid, ""))
    monkeypatch.setattr(jobs, "pid_alive", lambda pid: False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append(("group", pgid, sig)))
    monkeypatch.setattr(os, "kill", lambda pid, sig: sent.append(("pid", pid, sig)))
    jobs.stop("j", root=root, grace_s=0.2)
    assert ("group", 4000, signal.SIGTERM) in sent and ("group", 4000, signal.SIGKILL) in sent
    # the setsid child tree is signalled directly; in-group children are left to killpg
    assert ("pid", 4003, signal.SIGTERM) in sent and ("pid", 4003, signal.SIGKILL) in sent
    assert ("pid", 4004, signal.SIGTERM) in sent
    assert ("pid", 4004, signal.SIGKILL) not in sent          # start time changed: not ours any more
    assert not [s for s in sent if s[0] == "pid" and s[1] in (4001, 4002)]
    assert not [s for s in sent if s[0] == "pid" and s[1] in (5000, 1)]


@pytest.mark.skipif(not shutil.which("ps"), reason="no ps")
def test_stop_ends_a_real_setsid_child_through_the_ps_tree(monkeypatch, tmp_path):
    """Real processes: the job starts normally; stop then runs its Darwin branch (ps tree), which must also end the
    child that called setsid and so is out of reach of killpg."""
    pidfile = tmp_path / "escaped.pid"
    code = ("import os, subprocess, sys, time; "
            "p = subprocess.Popen(['sleep', '300'], start_new_session=True); "
            f"open({str(pidfile)!r}, 'w').write(str(p.pid)); time.sleep(300)")
    jobs.start("esc", [sys.executable, "-c", code], root=tmp_path / "jobs", cwd=str(tmp_path))
    for _ in range(100):
        if pidfile.is_file() and pidfile.read_text():
            break
        time.sleep(0.1)
    escaped = int(pidfile.read_text())
    running = jobs.status("esc", root=tmp_path / "jobs")  # identity verified the Linux way, before the switch
    assert running.state == jobs.RUNNING
    try:
        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.setattr(jobs, "status", lambda name, root=None: running)
        jobs.stop("esc", root=tmp_path / "jobs", grace_s=2)
        for _ in range(50):
            if not jobs.pid_alive(escaped):
                break
            time.sleep(0.1)
        assert not jobs.pid_alive(escaped)
    finally:
        monkeypatch.undo()
        try:
            os.kill(escaped, signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_stop_does_not_scan_the_tree_on_linux(monkeypatch, tmp_path):
    root = _run_dir(tmp_path, 4000, "x", "y")
    sent = []
    monkeypatch.setattr(jobs, "status", lambda name, root=None: jobs.Status(name=name, state=jobs.RUNNING))
    monkeypatch.setattr(jobs, "_ps_table", lambda: pytest.fail("Linux stop must not read the ps table"))
    monkeypatch.setattr(jobs, "pid_alive", lambda pid: False)
    monkeypatch.setattr(os, "killpg", lambda pgid, sig: sent.append((pgid, sig)))
    jobs.stop("j", root=root, grace_s=0.1)
    assert sent == [(4000, signal.SIGTERM), (4000, signal.SIGKILL)]


# ---------------------------------------------------------------- jobs_mem
PS_MEM = """\
 4000   900  4000  1000
 4001  4000  4000  2000
 4003  4000  4003  4000
 4004  4003  4003  8000
 5000     1  5000  9999
"""


def test_members_kb_on_darwin_sums_rss_of_group_and_tree(darwin, monkeypatch):
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, PS_MEM, ""))
    pids, used = jobs_mem.members_kb(4000, 4000, 4000)  # the supervisor (4000) itself is skipped
    assert sorted(pids) == [4001, 4003, 4004] and used == 2000 + 4000 + 8000


def test_members_kb_without_ps_is_empty_not_a_crash(darwin, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("ps")
    monkeypatch.setattr(subprocess, "run", boom)
    assert jobs_mem.members_kb(4000, 4000, 4000) == ([], 0)


def test_machine_memory_from_sysctl_when_there_is_no_proc(darwin, monkeypatch):
    class NoFiles:  # no /proc/meminfo and no cgroup file, as on macOS
        def __init__(self, *a):
            pass

        def read_text(self):
            raise OSError("no such file")
    monkeypatch.setattr(jobs_mem, "Path", NoFiles)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "17179869184\n", ""))
    assert jobs_mem._machine_limit_kb() == 16 * 1024 * 1024
    assert jobs_mem.parse_size_kb("50%") == 8 * 1024 * 1024


def test_memory_cap_on_darwin_uses_the_watchdog(darwin, monkeypatch):
    monkeypatch.setattr(jobs_mem, "_LINUX", False)  # no systemd scope on macOS
    monkeypatch.delenv("NEXUS_LITE_MEM_ENFORCER", raising=False)
    monkeypatch.delenv("XRUN_MEM_ENFORCER", raising=False)
    monkeypatch.setattr(shutil, "which", lambda name: "/bin/ps" if name == "ps" else None)
    assert jobs_mem.pick_enforcer(1024) == "watchdog"
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert jobs_mem.pick_enforcer(1024) == "none"
