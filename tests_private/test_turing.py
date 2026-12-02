"""Private Turing/SLURM backend (nexus_lite_private): ssh, sbatch and status paths with ssh mocked."""
import json
import os
import subprocess
import sys

import pytest

import nexus_lite as nl
from nexus_lite import cli, compute
import nexus_lite_private as priv
from nexus_lite_private import turing


def _fake_ssh(tmp_path, extra_env=None):
    def fake_ssh_stdin(host, remote_cmd, stdin_text, timeout=300.0, jump_host=None):
        env = dict(os.environ)
        env["HOME"] = str(tmp_path)
        env["NEXUS_LITE_RUNTIME_ROOT"] = str(tmp_path / ".cache" / "nexus_lite")
        env.update(extra_env or {})
        return subprocess.run([sys.executable, "-I", "-"], input=stdin_text, text=True,
                              capture_output=True, env=env, timeout=timeout)
    return fake_ssh_stdin


def test_overlay_registers_turing_and_hpc():
    assert {"turing", "hpc"} <= set(compute.backend_targets())
    st = compute.overlay_status()
    assert st["installed"] is True and st["package"] == "nexus_lite_private"
    assert "turing" in st["extra_targets"]


def test_turing_ssh_mocked_via_compute_run(monkeypatch, tmp_path):
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path))
    res = nl.compute_run(
        "turing", mode="ssh",
        python="nl.stm_write('t1', kind='task', status='completed', summary='turing ok'); RESULT = len(nl.stm_list())",
    )
    assert res["ok"] is True and res["target"] == "turing" and res["mode"] == "ssh" and res["result"] == 1
    # scheduler fields are part of every turing result (None outside SLURM)
    assert res["slurm_job_id"] is None and res["slurm_nodelist"] is None


def test_turing_result_reports_slurm_env(monkeypatch, tmp_path):
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path, {"SLURM_JOB_ID": "77", "SLURMD_NODENAME": "n1"}))
    res = priv.run_on_turing(mode="ssh", python="RESULT = 1")
    assert res["slurm_job_id"] == "77" and res["slurm_nodelist"] == "n1"


def test_turing_sbatch_submit_and_status(monkeypatch, tmp_path):
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, out in (("sbatch", "4242;cluster"), ("squeue", "RUNNING")):
        f = bindir / name
        f.write_text(f"#!/bin/sh\necho '{out}'\n")
        f.chmod(0o755)
    path = f"{bindir}{os.pathsep}{os.environ['PATH']}"
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path, {"PATH": path}))
    sub = priv.run_on_turing(mode="sbatch", python="RESULT = 1", job_id="job-priv1")
    assert sub["ok"] is True and sub["status"] == "submitted" and sub["slurm_job_id"] == "4242"
    st = priv.turing_job_status("job-priv1", slurm_job_id="4242")
    assert st["ok"] is True and st["status"] == "running"


def test_cli_compute_turing_ssh(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path))
    rc = cli.main(["compute", "turing", "--mode", "ssh", "--python", "RESULT = 5"])
    assert rc == 0
    assert json.loads(capsys.readouterr().out)["result"] == 5


def test_cli_info_reports_overlay(capsys):
    assert cli.main(["info"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["private_overlay"]["installed"] is True
    assert "turing" in out["compute_targets"]


# --- job contract (submit/status/fetch/cancel) ---------------------------------------------------------------------

def _slurm_bin(tmp_path, squeue="", sacct=""):
    b = tmp_path / "bin"
    b.mkdir()
    for name, out in (("squeue", squeue), ("sacct", sacct), ("scancel", "")):
        f = b / name
        f.write_text(f"#!/bin/sh\necho '{out}' | sed '/^$/d'\necho \"$0 $@\" >> '{tmp_path}/calls'\n")
        f.chmod(0o755)
    return {"PATH": f"{b}:{os.environ['PATH']}"}


def test_job_backend_has_the_four_verbs():
    b = compute.backend_targets()["turing"]
    assert all(callable(getattr(b, v)) for v in ("submit", "status", "fetch", "cancel"))
    with pytest.raises(ValueError):
        turing.turing_status("nocolon")


def test_submit_returns_persistable_id(monkeypatch):
    seen = {}

    def fake_run(**kw):
        seen.update(kw)
        return {"ok": True, "job_id": "j1", "slurm_job_id": "42"}

    monkeypatch.setattr(turing, "run_on_turing", fake_run)
    rid = turing.turing_submit("echo hi", {"a.txt": "x"}, {"cpus": 4, "gpu": "l40s", "time": "01:00:00", "outputs": ["o.txt"]})
    assert rid == "j1:42"
    assert seen["mode"] == "sbatch" and seen["gres"] == "gpu:l40s" and seen["cpus"] == 4
    assert seen["collect_files"] == ["o.txt"] and seen["files"] == {"a.txt": "x"}
    monkeypatch.setattr(turing, "run_on_turing", lambda **kw: {"ok": False, "stderr": "denied"})
    with pytest.raises(RuntimeError, match="denied"):
        turing.turing_submit("x", {}, {})


@pytest.mark.parametrize("squeue,sacct,state,rc", [
    ("PENDING", "", "queued", None),
    ("RUNNING", "", "running", None),
    ("", "COMPLETED|0:0", "done", 0),
    ("", "FAILED|3:0", "failed", 3),
    ("", "TIMEOUT|0:0", "failed", 0),
    ("", "CANCELLED by 1|0:0", "cancelled", 0),
])
def test_status_maps_slurm_states(monkeypatch, tmp_path, squeue, sacct, state, rc):
    monkeypatch.setattr(turing, "turing_job_status", lambda *a, **k: {"status": "pending"})
    env = _slurm_bin(tmp_path, squeue, sacct)
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path, env))
    out = turing.turing_status("j1:42")
    assert out["state"] == state and out["rc"] == rc


def test_status_prefers_result_json(monkeypatch):
    monkeypatch.setattr(turing, "turing_job_status", lambda *a, **k: {"status": "completed", "rc": 0})
    assert turing.turing_status("j1:42") == {"state": "done", "rc": 0}


def test_fetch_writes_inside_dest_only(monkeypatch, tmp_path):
    monkeypatch.setattr(turing, "turing_job_status", lambda *a, **k: {
        "stdout": "o", "stderr": "e", "artifacts": {"sub/r.txt": "1", "../evil.txt": "2"}})
    dest = tmp_path / "d"
    dest.mkdir()
    names = turing.turing_fetch("j1:42", str(dest))
    assert names == ["stdout.txt", "stderr.txt", "sub/r.txt"] and (dest / "sub" / "r.txt").read_text() == "1"
    assert not (tmp_path / "evil.txt").exists()


def test_cancel_calls_scancel(monkeypatch, tmp_path):
    env = _slurm_bin(tmp_path)
    monkeypatch.setattr(turing, "_run_ssh_stdin", _fake_ssh(tmp_path, env))
    turing.turing_cancel("j1:42")
    assert "scancel 42" in (tmp_path / "calls").read_text()
