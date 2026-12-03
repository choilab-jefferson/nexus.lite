"""Batch runner: run a task set N-wide, one detached job + one ledger step + one validated sentinel per task.

``nexus-lite batch run TASKS.jsonl --cmd "loom run --task-file {task} --json" --workers 3 --out DIR``

Files in ``DIR`` are the whole runner state (no daemon): ``batch.json`` (task ids, in order), ``batch.tsv`` (step ledger,
one step per task id), ``.jobs/<id>/`` (the job run dir) and ``<id>/task.json`` + ``<id>/result.json``. The command's
stdout becomes ``result.json`` (written beside it, renamed into place only on exit 0), so a killed or failed task never
leaves a complete-looking sentinel. A rerun skips every task whose sentinel passes its assertion (valid JSON) now;
``--redo-existing`` forces all. ``status`` and ``collect`` print one table: id, status, exit code, usage.

Template placeholders (shell-quoted): ``{task}`` task.json path, ``{id}`` task id, ``{dir}`` the task's output dir.
Task id: ``id``, ``instance_id`` or ``task_id`` of the JSON line, else the 0-based line index.
"""
from __future__ import annotations

import json
import re
import shlex
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional

from . import jobs, ledger

ASSERT = f'{shlex.quote(sys.executable)} -c "import json,os; json.load(open(os.environ[\'SENTINEL\']))"'


class BatchError(RuntimeError):
    pass


def load_tasks(path, slice_: Optional[str] = None, filter_: Optional[str] = None) -> List[Dict]:
    """[{id, task}] in file order; slice `A:B` applies to the file order first, then the id regex filter."""
    tasks: List[Dict] = []
    for i, line in enumerate(Path(path).read_text().splitlines()):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError as e:
            raise BatchError(f"{path}:{i + 1}: not JSON ({e})")
        tid = str(next((obj[k] for k in ("id", "instance_id", "task_id") if isinstance(obj, dict) and k in obj), len(tasks)))
        if not jobs.NAME_RE.match(tid):
            raise BatchError(f"task id {tid!r} must match {jobs.NAME_RE.pattern}")
        tasks.append({"id": tid, "task": obj})
    if len({t["id"] for t in tasks}) != len(tasks):
        raise BatchError("duplicate task ids")
    if slice_ is not None:
        m = re.fullmatch(r"(\d*):(\d*)", slice_)
        if not m:
            raise BatchError(f"--slice needs A:B, got {slice_!r}")
        tasks = tasks[int(m[1] or 0):(int(m[2]) if m[2] else None)]
    if filter_:
        tasks = [t for t in tasks if re.search(filter_, t["id"])]
    return tasks


def _paths(out: Path, tid: str):
    return out / tid, out / tid / "result.json"


def _run_one(out: Path, t: Dict, template: str, redo: bool, notify: Optional[str]) -> Dict:
    tid = t["id"]
    d, sentinel = _paths(out, tid)
    d.mkdir(parents=True, exist_ok=True)
    (d / "task.json").write_text(json.dumps(t["task"]))
    kw = {"sentinel": sentinel, "assert_cmd": ASSERT}
    led = out / "batch.tsv"
    if ledger.begin(led, tid, no_skip=redo, **kw) == "SKIP":
        return {"id": tid, "state": "SKIP", "rc": 0}
    cmd = template
    for k, v in (("{task}", d / "task.json"), ("{id}", tid), ("{dir}", d)):
        cmd = cmd.replace(k, shlex.quote(str(v)))
    tmp = shlex.quote(str(d / "result.json.tmp"))
    wrapped = f"( {cmd} ) > {tmp} && mv {tmp} {shlex.quote(str(sentinel))}"
    sentinel.unlink(missing_ok=True)  # a stale result must not outlive a failed redo
    root = out / ".jobs"
    jobs.start(tid, wrapped, root=root, cwd=str(out), force=True)
    st = jobs.wait(tid, root=root)
    status = ledger.mark(led, tid, "OK" if st.state == jobs.OK else "FAIL", rc=st.rc, **kw)
    if notify:
        _notify(notify, tid, status, st.rc)
    return {"id": tid, "state": status, "rc": st.rc}


def _notify(target: str, tid: str, status: str, rc: Optional[int]) -> None:
    try:
        from .memory import mtm
        mtm.bus_send(target, "", sender="batch", kind="batch.done", data={"id": tid, "status": status, "rc": rc},
                     summary=f"{tid} {status} rc={rc}")
    except Exception as e:  # a lost notification must not fail the task
        print(f"batch: notify failed: {type(e).__name__}", file=sys.stderr)


def run(tasks_file, template: str, out, *, workers: int = 1, slice_=None, filter_=None, redo: bool = False,
        notify: Optional[str] = None) -> List[Dict]:
    out = Path(out).resolve()
    tasks = load_tasks(tasks_file, slice_, filter_)
    out.mkdir(parents=True, exist_ok=True)
    idx = out / "batch.json"
    known = json.loads(idx.read_text()) if idx.is_file() else []
    idx.write_text(json.dumps(known + [t["id"] for t in tasks if t["id"] not in known]))
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        return list(ex.map(lambda t: _run_one(out, t, template, redo, notify), tasks))


def _usage(result) -> str:
    if not isinstance(result, dict):
        return "-"
    u = result.get("usage")
    for k in ("done", "result"):
        if u is None and isinstance(result.get(k), dict):
            u = result[k].get("usage")
    if isinstance(u, dict):
        return " ".join(f"{k}={v}" for k, v in u.items()) or "-"
    return "-" if u is None else str(u)


def table(out) -> List[Dict]:
    """One row per task id: status (OK when the sentinel validates now, else the job state or PENDING), rc, usage."""
    out = Path(out).resolve()
    idx = out / "batch.json"
    if not idx.is_file():
        raise BatchError(f"no batch in {out}")
    rows = []
    for tid in json.loads(idx.read_text()):
        _, sentinel = _paths(out, tid)
        try:
            result = json.loads(sentinel.read_text())
        except (OSError, ValueError):
            result = None
        st = jobs.status(tid, root=out / ".jobs") if (out / ".jobs" / tid).is_dir() else None
        if result is not None:
            status, rc = "OK", 0
        elif st is None:
            status, rc = "PENDING", None
        else:
            status, rc = ("FAIL" if st.state == jobs.OK else st.state), st.rc  # OK job without a valid sentinel
        rows.append({"id": tid, "status": status, "rc": rc, "usage": _usage(result)})
    return rows


def render(rows: List[Dict]) -> str:
    lines = ["id\tstatus\trc\tusage"]
    lines += [f"{r['id']}\t{r['status']}\t{'-' if r['rc'] is None else r['rc']}\t{r['usage']}" for r in rows]
    lines.append(f"# {sum(r['status'] == 'OK' for r in rows)}/{len(rows)} OK")
    return "\n".join(lines)


def collect(out) -> str:
    """The table, plus ``results.jsonl`` (one {id, status, rc, usage} line per task) next to the sentinels."""
    rows = table(out)
    (Path(out) / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return render(rows)


def add_parser(sub) -> None:
    p = sub.add_parser("batch", help="Run a task set N-wide with sentinels: run|status|collect")
    bs = p.add_subparsers(dest="batch_subcommand")
    r = bs.add_parser("run", help="run TASKS.jsonl through --cmd, one job per task")
    r.add_argument("tasks", help="JSONL file, one task per line")
    r.add_argument("--cmd", required=True, help="command template; {task} {id} {dir}; stdout becomes result.json")
    r.add_argument("--workers", type=int, default=1)
    r.add_argument("--slice", dest="slice_", metavar="A:B", default=None)
    r.add_argument("--filter", dest="filter_", metavar="RE", default=None, help="only task ids matching RE")
    r.add_argument("--redo-existing", action="store_true", help="rerun tasks whose sentinel is valid")
    r.add_argument("--notify", metavar="TARGET", default=None, help="bus target told `batch.done` per task")
    r.add_argument("--out", required=True)
    for name in ("status", "collect"):
        s = bs.add_parser(name, help=f"{name}: one table (status, exit code, usage)")
        s.add_argument("--out", required=True)


def handle(a) -> int:
    try:
        if a.batch_subcommand == "run":
            res = run(a.tasks, a.cmd, a.out, workers=a.workers, slice_=a.slice_, filter_=a.filter_,
                      redo=a.redo_existing, notify=a.notify)
            print(render(table(a.out)))
            return 0 if all(r["state"] in ("OK", "SKIP") for r in res) else 1
        if a.batch_subcommand in ("status", "collect"):
            print(collect(a.out) if a.batch_subcommand == "collect" else render(table(a.out)))
            return 0
    except BatchError as e:
        print(f"batch: {e}", file=sys.stderr)
        return 2
    print("usage: nexus-lite batch run|status|collect", file=sys.stderr)
    return 2
