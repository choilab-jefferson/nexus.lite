"""nexus_lite.batch: N-wide task runner with job + ledger step + validated sentinel per task (mock commands only)."""
import json
import sys
from pathlib import Path

import pytest

from nexus_lite import batch, cli

PY = sys.executable
CODE = ("import json,sys,time;t=json.load(open(sys.argv[1]));time.sleep(t.get('sleep',0));"
        "sys.exit(3) if t.get('fail') else print(json.dumps({'status':'ok','usage':{'tokens':t['n']}}))")


def _tasks(tmp_path, n=6, **extra):
    p = tmp_path / "tasks.jsonl"
    p.write_text("".join(json.dumps({"id": f"t{i}", "n": i, **extra.get(f"t{i}", {})}) + "\n" for i in range(n)))
    return p



def _run(tmp_path, tasks, **kw):
    counter = tmp_path / "ran.txt"
    # the counter line goes to stdout of the wrapped group, so keep it out of result.json: write it first
    cmd = f"echo {{id}} >> {counter}; {PY} -c \"{CODE}\" {{task}}"
    res = batch.run(tasks, cmd, tmp_path / "out", workers=3, **kw)
    ran = counter.read_text().split() if counter.exists() else []
    counter.unlink(missing_ok=True)
    return res, sorted(ran)


def test_six_tasks_three_workers_all_sentinels(tmp_path):
    res, ran = _run(tmp_path, _tasks(tmp_path))
    assert ran == [f"t{i}" for i in range(6)]
    for i in range(6):
        r = json.loads((tmp_path / "out" / f"t{i}" / "result.json").read_text())
        assert r["usage"] == {"tokens": i}
    assert all(r["state"] == "OK" for r in res)


def test_rerun_skips_validated_and_runs_only_missing(tmp_path):
    tasks = _tasks(tmp_path)
    _run(tmp_path, tasks)
    for i in (1, 4):  # simulate a kill mid-way: two sentinels never written
        (tmp_path / "out" / f"t{i}" / "result.json").unlink()
    (tmp_path / "out" / "t2" / "result.json").write_text("{torn")  # torn sentinel fails its assertion
    res, ran = _run(tmp_path, tasks)
    assert ran == ["t1", "t2", "t4"]
    assert {r["id"]: r["state"] for r in res}["t0"] == "SKIP"
    assert all((tmp_path / "out" / f"t{i}" / "result.json").is_file() for i in range(6))


def test_redo_existing_reruns_all(tmp_path):
    tasks = _tasks(tmp_path)
    _run(tmp_path, tasks)
    _, ran = _run(tmp_path, tasks, redo=True)
    assert ran == [f"t{i}" for i in range(6)]


def test_slice_and_filter(tmp_path):
    tasks = _tasks(tmp_path)
    _, ran = _run(tmp_path, tasks, slice_="1:4", filter_="t[23]")
    assert ran == ["t2", "t3"]


def test_failed_task_has_no_sentinel_and_reruns(tmp_path):
    tasks = _tasks(tmp_path, n=2, t1={"fail": True})
    res, _ = _run(tmp_path, tasks)
    assert {r["id"]: r["state"] for r in res} == {"t0": "OK", "t1": "FAIL"}
    assert not (tmp_path / "out" / "t1" / "result.json").exists()
    rows = {r["id"]: r for r in batch.table(tmp_path / "out")}
    assert rows["t1"]["status"] == "FAIL" and rows["t1"]["rc"] == 3


def test_collect_table_matches_result_files(tmp_path, capsys):
    _run(tmp_path, _tasks(tmp_path, n=3, t2={"fail": True}))
    out = tmp_path / "out"
    assert cli.main(["batch", "collect", "--out", str(out)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "id\tstatus\trc\tusage"
    assert lines[1:4] == ["t0\tOK\t0\ttokens=0", "t1\tOK\t0\ttokens=1", "t2\tFAIL\t3\t-"]
    got = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    for g in got:
        f = out / g["id"] / "result.json"
        assert (g["status"] == "OK") == f.is_file()
        if f.is_file():
            assert g["usage"] == f"tokens={json.loads(f.read_text())['usage']['tokens']}"


def test_status_pending_before_run(tmp_path, capsys):
    out = tmp_path / "out"
    out.mkdir()
    (out / "batch.json").write_text('["a"]')
    assert cli.main(["batch", "status", "--out", str(out)]) == 0
    assert "a\tPENDING\t-\t-" in capsys.readouterr().out


def test_cli_run_exit_code_and_notify(tmp_path, monkeypatch, capsys):
    sent = []
    from nexus_lite.memory import mtm
    monkeypatch.setattr(mtm, "bus_send", lambda target, body, **kw: sent.append((target, kw["kind"], kw["data"])))
    tasks = _tasks(tmp_path, n=2, t1={"fail": True})
    rc = cli.main(["batch", "run", str(tasks), "--cmd", f"{PY} -c \"{CODE}\" {{task}}", "--workers", "2",
                   "--notify", "lead", "--out", str(tmp_path / "out")])
    assert rc == 1
    assert sorted((t, k, d["id"], d["status"]) for t, k, d in sent) == [
        ("lead", "batch.done", "t0", "OK"), ("lead", "batch.done", "t1", "FAIL")]


def test_bad_inputs(tmp_path):
    p = tmp_path / "t.jsonl"
    p.write_text('{"id":"a"}\n{"id":"a"}\n')
    with pytest.raises(batch.BatchError):
        batch.load_tasks(p)
    with pytest.raises(batch.BatchError):
        batch.load_tasks(_tasks(tmp_path), slice_="x")
