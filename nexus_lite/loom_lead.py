"""Lead side of loom workers over the file bus (docs/specs/lead-loom.md): no daemon, no resident process.

Verbs (`nexus-lite loom ...`): ``workers start|ls|stop``, ``send NAME TASK``, ``wait NAME|--all``, ``collect``.
Workers are `loom serve` processes run as lite jobs (`jobs.start`, which also sends the terminal `job` message).
Everything the lead knows is derived from files: `msg/<worker>/` (what it sent), `msg/<lead>/` (what came back),
`sess/` heartbeats, job run dirs, the usage rollup and the policy file. Any process can run any verb.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from . import filebus, jobs, sandbox, usage
from .store import SqliteStore
from ._db import get_bus_dir, get_workspace
from .artifacts import mkdir_private, replace_private
from .loom import DEFAULT_EXIT_CODES, LoomAdapter, _dur, find_loom, loom_env

LEAD = "lead"
INTERRUPTED = DEFAULT_EXIT_CODES["interrupted"]
_CODE_NAME = {v: k for k, v in DEFAULT_EXIT_CODES.items()}
BUDGET_MAX_WALL = "30m"  # default `--max-wall` for a class that sets `max_usd` but no `max_wall`
NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")  # spec lead-loom.md: session name

# Policy is data (`<workspace>/loom-policy.json` overlays this). Strength follows the model class: a frontier model
# gets a light audit (no caps), a weaker one is held by the harness (turn/wall/USD caps, retries), a local one is
# sealed (egress false: the worker runs in the sandbox with no network). Each field maps onto a flag or file that
# already exists; there is no extra control layer.
DEFAULT_POLICY: Dict[str, Any] = {
    "default_class": "frontier",
    "classes": {
        "frontier": {"egress": True},
        # `retry_on` is empty by default: a re-send repeats a task that may already have had side effects, so
        # retrying (e.g. `"retry_on": [130]` for interrupted) is an explicit opt-in per class in loom-policy.json.
        "weak": {"egress": True, "max_turns": 20, "max_wall": "30m", "max_usd": 1.0, "retries": 2, "retry_on": []},
        "local": {"egress": False, "max_turns": 20, "max_wall": "30m", "retries": 1, "retry_on": []},
    },
}


class LeadError(RuntimeError):
    pass


def policy_path() -> Path:
    return get_workspace() / "loom-policy.json"


def load_policy() -> Dict[str, Any]:
    pol = json.loads(json.dumps(DEFAULT_POLICY))
    try:
        user = json.loads(policy_path().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return pol
    pol["default_class"] = user.get("default_class", pol["default_class"])
    for k, v in (user.get("classes") or {}).items():  # per class, per field: a partial overlay keeps `egress: false`
        pol["classes"].setdefault(k, {}).update(v)
    return pol


def class_of(name: str) -> Dict[str, Any]:
    pol = load_policy()
    cls = pol["classes"].get(name)
    if cls is None:
        raise LeadError(f"unknown policy class {name!r} (have: {', '.join(sorted(pol['classes']))})")
    return cls


# ---------------------------------------------------------------- workers
def _wdir() -> Path:
    return get_workspace() / "loom-workers"


def _job(name: str) -> str:
    return f"loom-{name}"


def _bus() -> filebus.Bus:
    return filebus.open_bus(get_bus_dir())


def _check_worker(name: str) -> str:
    if not isinstance(name, str) or not NAME_RE.match(name) or name in (LEAD, filebus.ALL):
        raise LeadError(f"worker name must match {NAME_RE.pattern} and not be {LEAD!r} or {filebus.ALL!r}: {name!r}")
    return name


def load_worker(name: str) -> Dict[str, Any]:
    _check_worker(name)
    try:
        return json.loads((_wdir() / f"{name}.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise LeadError(f"no such worker: {name}") from None


def list_workers() -> List[Dict[str, Any]]:
    out = []
    for p in sorted(_wdir().glob("*.json")):
        try:
            out.append(json.loads(p.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return out


def serve_argv(name: str, cls: Dict[str, Any], *, provider=None, model=None, workspace=None, loom_bin=None,
               adapter: Optional[LoomAdapter] = None) -> List[str]:
    """`loom serve` argv for a worker: class caps become serve flags, `egress: false` wraps it in the sandbox."""
    path = loom_bin or find_loom()
    if not path:
        raise LeadError("loom binary not found (set LOOM_BIN or run `nexus-lite loom install`)")
    bus = str(get_bus_dir().resolve())
    argv = [path, "serve", "--bus-dir", bus, "--name", name]
    # USD is only known when a turn ends, so `max_usd` can overshoot by one turn; a class with `max_usd` and no
    # `max_wall` gets a default one, which bounds that turn.
    max_wall = cls.get("max_wall") or (BUDGET_MAX_WALL if cls.get("max_usd") is not None else None)
    for flag, val in (("--workspace", workspace), ("--provider", provider), ("--model", model),
                      ("--max-turns", cls.get("max_turns")), ("--max-wall", _dur(max_wall)),
                      ("--idle-timeout", _dur(cls.get("idle_timeout")))):
        if val is not None:
            argv += [flag, str(val)]
    if cls.get("egress", True):
        return argv
    ad = adapter or LoomAdapter(bin=path, sandbox={"net": "none"})
    return ad._wrap(argv, workspace, [bus], provider, model)  # SandboxError when there is no backend: never run it unsealed


def start_worker(name: str, *, klass: Optional[str] = None, provider=None, model=None, workspace=None,
                 startup_timeout: float = 15.0) -> Dict[str, Any]:
    _check_worker(name)
    cname = klass or load_policy()["default_class"]
    cls = class_of(cname)
    ws = str(Path(workspace).resolve()) if workspace else os.getcwd()
    argv = serve_argv(name, cls, provider=provider, model=model, workspace=ws)
    bus = _bus()
    t0 = time.time()
    if cls.get("egress", True):  # a cloud-capable worker gets ONE provider's keys, not the lead's whole environment
        st = jobs.start(_job(name), argv, cwd=ws, notify=LEAD, env_replace=True,
                        env=loom_env(provider=provider, model=model, egress=True))
    else:  # sandboxed: serve_argv's wrapper builds the sealed env itself
        st = jobs.start(_job(name), argv, cwd=ws, notify=LEAD)
    if st["state"] == "already started":  # same argv and cwd: it is up, leave it alone
        try:
            return load_worker(name)
        except LeadError:
            pass
    deadline = time.monotonic() + startup_timeout
    exit_check_after = time.monotonic() + 0.5  # a process that is not running before this may still be starting
    while True:
        sess = bus.read_session(name) or {}
        # `updated` after our start: a crashed predecessor's sess file stays `live` for its ttl
        if sess.get("live") and (sess.get("agent") or {}).get("kind") == "loom" and float(sess.get("updated") or 0) >= t0:
            break
        js = jobs.status(_job(name))
        if js.state != jobs.RUNNING and time.monotonic() > exit_check_after:
            raise LeadError(f"worker {name} exited at startup: {js.line()}: " + " | ".join(jobs.tail(_job(name), 3)))
        if time.monotonic() >= deadline:
            try:
                jobs.stop(_job(name))
            except jobs.JobError:
                pass
            raise LeadError(f"worker {name} did not register within {startup_timeout}s")
        time.sleep(0.05)
    rec = {"name": name, "class": cname, "provider": provider, "model": model, "workspace": ws,
           "job": _job(name), "started": time.time(), "job_state": st["state"]}
    mkdir_private(_wdir())
    replace_private(_wdir() / f"{name}.json", json.dumps(rec, indent=2, sort_keys=True) + "\n")
    return rec


def _alive(w: Dict[str, Any]) -> bool:
    """The worker process is running (job identity verified): a crashed serve keeps a `live` sess file for ttl_s."""
    return jobs.status(w["job"]).state == jobs.RUNNING


# ---------------------------------------------------------------- ledger (derived, never stored)
def _inbox(bus: filebus.Bus, lead: str, with_body: bool = True) -> List[Dict[str, Any]]:
    """`with_body=False` skips the blob reads: status and usage live in `data`, only `collect` shows the text."""
    out = []
    for mid in bus.list_ids(lead):
        rec = bus.read_message(lead, mid)
        if rec is not None:
            out.append(dict(rec, data=rec.get("data") if isinstance(rec.get("data"), dict) else {},
                            body=bus.message_body(rec, lead) if with_body else None))
    return out


def _results(inbox: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """request id -> its `loom.result`. Re-run turns (an `interrupted` result, then the resumed turn's result)
    dedupe by request id: a non-interrupted result beats an interrupted one, otherwise the first wins."""
    res: Dict[str, Dict[str, Any]] = {}
    for m in inbox:
        if m["kind"] != "loom.result":
            continue
        rid = (m.get("meta") or {}).get("corr") or m["data"].get("request")
        old = res.get(rid)
        if old is None or (old["data"].get("exit_code") == INTERRUPTED and m["data"].get("exit_code") != INTERRUPTED):
            res[rid] = m
    return res


def _inflight(name: str) -> Optional[str]:
    try:
        return json.loads((get_bus_dir() / "state" / f"{name}.json").read_text(encoding="utf-8")).get("inflight")
    except (OSError, ValueError):
        return None


def tasks_of(bus: filebus.Bus, name: str, results: Dict[str, Dict[str, Any]], alive: bool) -> List[Dict[str, Any]]:
    """One row per `loom.task` sent to `name`: status is the result's, else pending (worker up), interrupted (it
    died while this turn was in flight) or unstarted (it never reached the task)."""
    inflight = _inflight(name)
    rows = []
    for mid in bus.list_ids(name):
        m = bus.read_message(name, mid)
        if m is None or m["kind"] not in ("loom.task", "loom.followup"):
            continue
        r = results.get(mid)
        row = {"worker": name, "task": mid, "origin": (m.get("meta") or {}).get("task_id") or mid,
               "prompt": (m.get("data") or {}).get("prompt")}
        if r is not None:
            d = r["data"]
            code = d.get("exit_code")
            tk = usage.tokens_of(d.get("usage"))
            row.update(status=_CODE_NAME.get(code, str(d.get("status") or "unknown")), exit_code=code, rid=r.get("id") or mid,
                       result=r.get("body"), usage=d.get("usage") or {}, tokens=tk, trace=d.get("trace"))
        elif alive:
            row.update(status="pending", exit_code=None)
        else:
            row.update(status="interrupted" if mid == inflight else "unstarted", exit_code=None)
        rows.append(row)
    return rows


def collect(names: Optional[Sequence[str]] = None, lead: str = LEAD) -> List[Dict[str, Any]]:
    """Per task: worker, status, exit code, result text, usage, usd, trace path. Also files each new result's usage
    in the rollup (agent = worker, run = task id), once."""
    bus = _bus()
    results = _results(_inbox(bus, lead))
    file_usage(bus, lead)
    rows = []
    for w in [load_worker(n) for n in names] if names else list_workers():
        alive = _alive(w)
        for r in tasks_of(bus, w["name"], results, alive):
            r["class"], r["usd"] = w["class"], None
            if r.get("tokens"):
                r["usd"] = usage.cost_usd(w.get("model"), r["tokens"])
            r["trace"] = _abs_trace(r.get("trace"))
            rows.append(r)
    return rows


def file_usage(bus: filebus.Bus, lead: str = LEAD) -> None:
    """File each result's usage in the rollup (agent = worker, run = request id), once per result message: the
    `usage:seen:` claim is an atomic set-if-absent, so concurrent lead processes cannot double-record. Every
    `loom.result` counts, not the deduped view: a steer that reached a turn boundary starts its own turn, and an
    interrupted result stays filed after the resumed turn's result replaces it (the tokens were spent). `enforce`
    calls this before it reads the rollup, because `loom serve` never writes it."""
    workers = list_workers()
    models = {w["name"]: w.get("model") for w in workers}
    owner = {t["task"]: w["name"] for w in workers for t in tasks_of(bus, w["name"], {}, True)}
    for m in _inbox(bus, lead, False):
        if m["kind"] != "loom.result":
            continue
        d = m["data"]
        req = (m.get("meta") or {}).get("corr") or d.get("request")
        name = owner.get(req) or m.get("sender")  # a steer's request id is no task: its sender owns it
        if name in models and any(usage.tokens_of(d.get("usage")).values()):
            usage.record_once(f"usage:seen:{name}:{m.get('id') or req}", name, req, models[name], d.get("usage") or {})


def _abs_trace(t: Optional[str]) -> Optional[str]:
    return str(get_bus_dir() / t) if isinstance(t, str) and not os.path.isabs(t) else t


# ---------------------------------------------------------------- send / stop / wait
SEND_CLAIM_TTL = 60.0  # far above the critical section (two ledger reads, one send), so it never expires mid-send


def _admit(w: Dict[str, Any], bus: filebus.Bus, lead: str) -> None:
    """Budget gate every verb that can start a model turn passes (send, queue, followup, steer): the worker is up, the
    rollup is current, the global budget and the class `max_usd` (a `weak` class stays harness-enforced even without
    `wait`) have room."""
    name = w["name"]
    if not _alive(w):
        raise LeadError(f"worker {name} is not running: {jobs.status(w['job']).line()}")
    file_usage(bus, lead)  # the rollup must be current before the budget check
    try:
        usage.check_budget()
    except usage.BudgetExhausted as e:
        raise LeadError(str(e)) from e
    cap = class_of(w["class"]).get("max_usd")
    if cap is not None and usage.summary("agent").get(name, {}).get("usd", 0.0) >= cap:
        raise LeadError(f"worker {name} reached its class max_usd {cap}")


def send(name: str, task: str, *, queue: bool = False, origin: Optional[str] = None, lead: str = LEAD,
         kind: str = "loom.task") -> str:
    """One `loom.task` to a worker. One task at a time: refused while an earlier task has no result, unless `queue`
    (`followup` is a queued send of kind `loom.followup`). The budget gate and the send claim apply to every call."""
    w = load_worker(name)
    bus = _bus()
    _admit(w, bus, lead)
    meta = {"reply_to": lead, **({"task_id": origin} if origin else {})}
    # check-then-send must be atomic or two concurrent sends both pass the busy check: a store claim (set-if-absent
    # with a ttl, so a crashed holder frees itself) covers that window. The value is a unique token: the claim is
    # released only by its owner, and the owner re-checks it right before sending, so a holder that outlived the ttl
    # backs off instead of double-queueing or freeing someone else's claim. A queued send skips only the busy check.
    st, key, tok, t0 = SqliteStore(), f"loom:send:{name}", uuid.uuid4().hex, time.monotonic()
    while not st.set(key, tok, nx=True, ttl=SEND_CLAIM_TTL):
        if time.monotonic() - t0 > SEND_CLAIM_TTL + 1.0:  # slack: a stale claim is reclaimable once its ttl passes
            raise LeadError(f"worker {name}: another send holds the claim")
        time.sleep(0.01)
    try:
        if not queue:
            busy = [t["task"] for t in tasks_of(bus, name, _results(_inbox(bus, lead, False)), True) if t["status"] == "pending"]
            # a steer that reached a turn boundary runs a turn with no task row: unacked steer = still busy
            busy += [i for i in bus.unacked_ids(name) if (bus.read_message(name, i) or {}).get("kind") == "loom.steer"]
            if busy:
                raise LeadError(f"worker {name} is busy with {busy[0]} (use --queue or `loom wait {name}`)")
        if st.get(key) != tok:
            raise LeadError(f"worker {name}: send claim lost (took longer than {SEND_CLAIM_TTL:g}s)")
        return _send_task(bus, name, task, meta, lead, kind)
    finally:
        st.delete_if(key, tok)


def _send_task(bus: filebus.Bus, name: str, task: str, meta: Dict[str, Any], lead: str, kind: str = "loom.task") -> str:
    rec = bus.send(name, sender=lead, kind=kind, summary=kind, body="", data={"prompt": task}, meta=meta)
    bus.notify(name, rec["id"])
    return rec["id"]


def _control(name: str, kind: str, data: Dict[str, Any], lead: str = LEAD) -> str:
    bus = _bus()
    rec = bus.send(name, sender=lead, kind=kind, summary=kind, body="", data=data, meta={"reply_to": lead})
    bus.notify(name, rec["id"])
    return rec["id"]


def inject(name: str, text: str) -> str:
    if not _alive(load_worker(name)):
        raise LeadError(f"worker {name} is not running")
    return _control(name, "loom.inject", {"messages": [{"role": "user", "content": text}]})


def steer(name: str, text: str, lead: str = LEAD) -> str:
    """`loom.steer`: text appended before the worker's next model call; no reply of its own (the turn's result answers).
    At a turn boundary it starts a turn of its own, so it passes the same budget gate as a task."""
    _admit(load_worker(name), _bus(), lead)
    return _control(name, "loom.steer", {"prompt": text}, lead)


def followup(name: str, task: str, lead: str = LEAD) -> str:
    """`loom.followup`: a task a running turn leaves unacked, so it runs as the next user turn with its own result.
    Never refused as busy: queueing behind the running task is its purpose."""
    return send(name, task, queue=True, lead=lead, kind="loom.followup")


def stop_worker(name: str, *, grace: float = 10.0, kill: bool = False, reason: Optional[str] = None) -> str:
    """`loom.stop` (honoured at the next turn boundary), then TERM/KILL the job when it is still up after `grace`.
    `kill` skips the message: the in-flight turn dies and shows up as interrupted."""
    w = load_worker(name)
    if not _alive(w):
        return "not running"
    how = "killed"
    if not kill:
        _control(name, "loom.stop", {"reason": reason} if reason else {})
        t0 = time.monotonic()
        while time.monotonic() - t0 < grace and _alive(w):
            time.sleep(0.1)
        how = "stopped"
    if _alive(w):
        try:
            jobs.stop(w["job"])
        except jobs.JobError:  # it exited on its own between the check and the signal
            pass
        how = "killed"
    return how


def _stop_sent(bus: filebus.Bus, w: Dict[str, Any]) -> bool:
    """A `loom.stop` was already sent to this run of the worker (message newer than its start): serve acks only
    the first, so repeats would pile up unacked and kill the worker again after a restart."""
    for mid in bus.list_ids(w["name"]):
        m = bus.read_message(w["name"], mid)
        if m is not None and m["kind"] == "loom.stop" and filebus.id_ms(mid) >= int(w["started"] * 1000):
            return True
    return False


def enforce(lead: str = LEAD, results: Optional[Dict[str, Dict[str, Any]]] = None,
            names: Optional[Sequence[str]] = None) -> List[str]:
    """Apply the policy data: stop workers past their class `max_usd` (or all of them when the global USD budget is
    spent), and resend an origin task whose result code is in the class `retry_on` while attempts <= `retries`.
    Returns what it did. Called by `wait`; safe to call from any process at any time."""
    bus = _bus()
    acts: List[str] = []
    results = results if results is not None else _results(_inbox(bus, lead))
    file_usage(bus, lead)  # before the budget check: `loom serve` never writes the rollup
    try:
        usage.check_budget()
        spent = False
    except usage.BudgetExhausted:
        spent = True
    by_agent = usage.summary("agent")
    for w in list_workers():
        if not _alive(w) or (names and w["name"] not in names):
            continue
        cls = class_of(w["class"])
        used = by_agent.get(w["name"], {}).get("usd", 0.0)
        if spent or (cls.get("max_usd") is not None and used >= cls["max_usd"]):
            if not _stop_sent(bus, w):
                _control(w["name"], "loom.stop", {"reason": "budget"})
                acts.append(f"stop {w['name']} (budget)")
            continue
        rows = tasks_of(bus, w["name"], results, True)
        busy = any(r["status"] == "pending" for r in rows)
        for r in rows:
            if busy or r["exit_code"] not in (cls.get("retry_on") or ()):
                continue
            tries = sum(1 for x in rows if x["origin"] == r["origin"]) - 1
            if tries < int(cls.get("retries", 0)) and r["task"] == [x for x in rows if x["origin"] == r["origin"]][-1]["task"]:
                try:
                    new = send(w["name"], r["prompt"], origin=r["origin"], lead=lead)
                except LeadError:  # budget spent meanwhile: stop the worker; otherwise it died or another lead sent
                    try:
                        usage.check_budget()
                    except usage.BudgetExhausted:
                        if _alive(w) and not _stop_sent(bus, w):
                            _control(w["name"], "loom.stop", {"reason": "budget"})
                            acts.append(f"stop {w['name']} (budget)")
                    break
                acts.append(f"retry {r['origin']} on {w['name']} as {new}")
                break
    return acts


def wait(names: Optional[Sequence[str]] = None, timeout: Optional[float] = None, lead: str = LEAD,
         policy: bool = True) -> bool:
    """Block until every worker's sent tasks have a result, or its worker is down (nothing more will come).
    Sleeps on the lead inbox wake-up path, rescanning every second. False on timeout."""
    deadline = None if timeout is None else time.monotonic() + timeout
    bus = _bus()
    ws = [load_worker(n) for n in names] if names else list_workers()
    with filebus.Waiter(get_bus_dir(), lead) as waiter:
        while True:
            results = _results(_inbox(bus, lead))
            if policy:
                enforce(lead, results, names)
            if not any(t["status"] == "pending" for w in ws if _alive(w)
                       for t in tasks_of(bus, w["name"], results, True)):
                return True
            left = 1.0 if deadline is None else min(1.0, deadline - time.monotonic())
            if left <= 0:
                return False
            waiter.wait(left)


def ls(lead: str = LEAD) -> List[Dict[str, Any]]:
    bus = _bus()
    results = _results(_inbox(bus, lead))
    sess = {s["name"]: s for s in bus.sessions()}
    out = []
    for w in list_workers():
        js = jobs.status(w["job"])
        alive = js.state == jobs.RUNNING
        rows = tasks_of(bus, w["name"], results, alive)
        s = sess.get(w["name"]) or {}
        state = "down" if not alive else "busy" if any(r["status"] == "pending" for r in rows) else "idle"
        out.append({"name": w["name"], "class": w["class"], "state": state, "heartbeat": s.get("updated"),
                    "tasks": len(rows), "done": sum(1 for r in rows if r.get("exit_code") is not None),
                    "job": js.line()})
    return out


# ---------------------------------------------------------------- cli
def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="nexus-lite loom", description="Lead protocol for loom workers over the bus.")
    sub = p.add_subparsers(dest="verb", required=True)
    w = sub.add_parser("workers", help="start | ls | stop").add_subparsers(dest="wverb", required=True)
    s = w.add_parser("start", help="Start loom serve workers as lite jobs")
    s.add_argument("names", nargs="+")
    s.add_argument("--class", dest="klass", default=None, help="policy class (default: policy default_class)")
    for f in ("provider", "model", "workspace"):
        s.add_argument(f"--{f}", default=None)
    s.add_argument("--startup-timeout", type=float, default=15.0)
    w.add_parser("ls", help="Workers: state, heartbeat, task counts").add_argument("--json", action="store_true")
    x = w.add_parser("stop", help="loom.stop, then terminate after --grace")
    x.add_argument("names", nargs="*")
    x.add_argument("--all", action="store_true")
    x.add_argument("--kill", action="store_true", help="no loom.stop: end the process now")
    x.add_argument("--grace", type=float, default=10.0)
    d = sub.add_parser("send", help="Send one task (TEXT, or - for stdin)")
    d.add_argument("name")
    d.add_argument("task")
    d.add_argument("--queue", action="store_true", help="allow while the worker has an unfinished task")
    i = sub.add_parser("inject", help="Append a user message to the worker's context before its next turn")
    i.add_argument("name")
    i.add_argument("text")
    e = sub.add_parser("steer", help="Append a user message before the worker's next model call (loom.steer)")
    e.add_argument("name")
    e.add_argument("text")
    f = sub.add_parser("followup", help="Queue a task as the next user turn after the running one (loom.followup)")
    f.add_argument("name")
    f.add_argument("task")
    t = sub.add_parser("wait", help="Wait until the worker(s) have no pending task")
    t.add_argument("name", nargs="?")
    t.add_argument("--all", action="store_true")
    t.add_argument("--timeout", type=float, default=None)
    t.add_argument("--no-policy", action="store_true", help="do not apply the policy file while waiting")
    c = sub.add_parser("collect", help="Per task: result, status, exit code, usage, trace path")
    c.add_argument("names", nargs="*")
    c.add_argument("--json", action="store_true")
    return p


def cli_main(argv: Sequence[str]) -> int:
    a = _parser().parse_args(list(argv))
    try:
        if a.verb == "workers":
            if a.wverb == "start":
                for n in a.names:
                    print(json.dumps(start_worker(n, klass=a.klass, provider=a.provider, model=a.model,
                                                  workspace=a.workspace, startup_timeout=a.startup_timeout)))
            elif a.wverb == "ls":
                rows = ls()
                print(json.dumps(rows, indent=2) if a.json else "".join(
                    f"{r['name']}\t{r['class']}\t{r['state']}\ttasks={r['tasks']}\tdone={r['done']}\theartbeat={r['heartbeat']}\n" for r in rows), end="")
            else:
                if bool(a.names) == a.all:
                    print("loom workers stop: give NAME... or --all", file=sys.stderr)
                    return 2
                for n in ([w["name"] for w in list_workers()] if a.all else a.names):
                    print(f"{n}\t{stop_worker(n, grace=a.grace, kill=a.kill)}")
        elif a.verb == "send":
            print(send(a.name, sys.stdin.read() if a.task == "-" else a.task, queue=a.queue))
        elif a.verb == "inject":
            print(inject(a.name, a.text))
        elif a.verb == "steer":
            print(steer(a.name, a.text))
        elif a.verb == "followup":
            print(followup(a.name, a.task))
        elif a.verb == "wait":
            if bool(a.name) == a.all:
                print("loom wait: give NAME or --all", file=sys.stderr)
                return 2
            return 0 if wait(None if a.all else [a.name], a.timeout, policy=not a.no_policy) else 124
        elif a.verb == "collect":
            rows = collect(a.names or None)
            if a.json:
                print(json.dumps(rows, indent=2))
            for r in ([] if a.json else rows):
                print(f"{r['worker']}\t{r['task']}\t{r['status']}\trc={r['exit_code']}\tusd={r['usd']}\t"
                      f"trace={r.get('trace') or '-'}")
    except (LeadError, KeyError, ValueError, OSError, jobs.JobError, filebus.BusError, sandbox.SandboxError) as e:
        print(f"loom {a.verb}: {e}", file=sys.stderr)
        return 1
    return 0
