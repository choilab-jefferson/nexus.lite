"""Lead protocol for loom workers (docs/specs/lead-loom.md): start 3 workers, send 6 tasks, stop one mid-way,
collect. Scripted fake `loom serve` (provider "mock"), jobs for processes, the file bus for everything else."""
import json
import os
import stat
import sys
import time

import pytest

from nexus_lite import _db, loom_lead as ll, usage
from nexus_lite.cli import main
from tests.test_loom_loop import FAKE, REPO

# like real loom: the in-flight turn id is written to state/<name>.json before the turn
FAKE_LEAD = FAKE.replace(
    '                if d["prompt"] == "slow":',
    '                os.makedirs(os.path.join(opt["--bus-dir"], "state"), exist_ok=True)\n'
    '                json.dump({{"inflight": mid}}, open(os.path.join(opt["--bus-dir"], "state", name + ".json"), "w"))\n'
    '                if d["prompt"] == "slow":')
assert FAKE_LEAD != FAKE


@pytest.fixture
def lead(tmp_path, monkeypatch):
    p = tmp_path / "loom"
    p.write_text(FAKE_LEAD.format(py=sys.executable, repo=REPO))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("LOOM_BIN", str(p))
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "ws"))
    monkeypatch.delenv("NEXUS_BUS_DIR", raising=False)
    (tmp_path / "ws").mkdir()
    yield tmp_path
    ll.cli_main(["workers", "stop", "--all", "--kill"])


def run(capsys, *argv):
    rc = main(["loom", *argv])
    cap = capsys.readouterr()
    if rc not in (0, 124):
        print("STDERR:", cap.err)
    return rc, cap.out


def test_three_workers_six_tasks_one_stopped(lead, capsys):
    for n in ("w1", "w2", "w3"):
        assert run(capsys, "workers", "start", n, "--provider", "mock")[0] == 0
    rc, out = run(capsys, "workers", "ls")
    assert rc == 0 and out.count("idle") == 3
    for i in range(2):  # two rounds: a worker takes one task at a time
        for n in ("w1", "w2", "w3"):
            assert run(capsys, "send", n, f"{n}-t{i}")[0] == 0
        assert run(capsys, "wait", "--all", "--timeout", "30")[0] == 0
    rc, _ = run(capsys, "send", "w3", "slow")
    assert rc == 0
    t0 = time.monotonic()  # the turn must be in flight before the kill, or "slow" would read as unstarted
    while time.monotonic() - t0 < 20:
        if ll._inflight("w3") is not None and ll.tasks_of(ll._bus(), "w3", {}, False)[-1]["status"] == "interrupted":
            break
        time.sleep(0.05)
    assert main(["loom", "send", "w3", "again"]) == 1  # busy: one task at a time
    assert run(capsys, "send", "w3", "queued", "--queue")[0] == 0
    assert run(capsys, "workers", "stop", "w3", "--kill")[0] == 0
    assert run(capsys, "wait", "--all", "--timeout", "30")[0] == 0
    rc, out = run(capsys, "collect", "--json")
    rows = json.loads(out)
    ok = [r for r in rows if r["status"] == "ok"]
    assert len(ok) == 6 and all(r["exit_code"] == 0 and r["result"].startswith("done: ") for r in ok)
    assert all(r["trace"].startswith(str(lead / "ws" / "bus")) for r in ok)
    by = {r["prompt"]: r for r in rows if r["worker"] == "w3"}
    assert by["slow"]["status"] == "interrupted" and by["queued"]["status"] == "unstarted"
    states = {r["name"]: r["state"] for r in ll.ls()}
    assert states == {"w1": "idle", "w2": "idle", "w3": "down"}


def test_stop_message_is_graceful(lead, capsys):
    assert run(capsys, "workers", "start", "g1", "--provider", "mock")[0] == 0
    assert run(capsys, "workers", "stop", "g1", "--grace", "20")[1].strip() == "g1\tstopped"


def test_rerun_turn_dedupes_by_request(lead):
    res = ll._results([
        {"kind": "loom.result", "meta": {"corr": "r1"}, "data": {"exit_code": 130}, "body": "a"},
        {"kind": "loom.result", "meta": {"corr": "r1"}, "data": {"exit_code": 0}, "body": "b"},
        {"kind": "loom.result", "meta": {"corr": "r1"}, "data": {"exit_code": 0}, "body": "c"}])
    assert res["r1"]["body"] == "b"


def filebus_open(lead):
    from nexus_lite import filebus
    return filebus.open_bus(lead / "ws" / "bus")


def test_budget_and_class_policy_are_data(lead, capsys):
    pol = {"classes": {"capped": {"egress": True, "max_usd": 0.5, "retries": 1, "retry_on": [130]}}}
    (lead / "ws" / "loom-policy.json").write_text(json.dumps(pol))
    assert run(capsys, "workers", "start", "c1", "--class", "capped", "--provider", "mock")[0] == 0
    assert run(capsys, "send", "c1", "hi")[0] == 0
    assert run(capsys, "wait", "c1", "--timeout", "30")[0] == 0
    usage.record("c1", "other-run", "m", {"input_tokens": 1})
    p = lead / "ws" / "prices.json"
    p.write_text(json.dumps({"version": 1, "models": {"m": {"input": 1e6, "output": 0, "cache_read": 0, "cache_write": 0}}}))
    usage.record("c1", "big", "m", {"input_tokens": 1})  # 1 USD > max_usd 0.5
    assert ll.enforce() == ["stop c1 (budget)"]
    assert ll.stop_worker("c1", grace=20) == "stopped"


def test_class_sets_serve_flags_and_seals_egress(lead, monkeypatch):
    pol = ll.load_policy()
    assert pol["classes"]["frontier"].get("max_turns") is None and pol["classes"]["local"]["egress"] is False
    argv = ll.serve_argv("x", pol["classes"]["weak"], provider="mock")
    assert argv[argv.index("--max-turns") + 1] == "20" and "--provider" in argv
    seen = {}

    def fake_wrap(self, a, ws=None, rw=(), provider=None, model=None):
        seen.update(argv=a, sandbox=self.sandbox, rw=list(rw), provider=provider, model=model)
        return ["sealed", *a]
    monkeypatch.setattr(ll.LoomAdapter, "_wrap", fake_wrap)
    sealed = ll.serve_argv("x", pol["classes"]["local"], provider="mock", model="mm")
    assert sealed[0] == "sealed" and seen["sandbox"] == {"net": "none"}
    assert seen["provider"] == "mock" and seen["model"] == "mm"   # reaches the key filter
    assert ll.serve_argv("x", pol["classes"]["frontier"], provider="mock")[0] != "sealed"


def _fake_worker(lead, name, model="m"):
    """A worker record with a loom.task and its loom.result in the lead inbox (no process needed)."""
    from nexus_lite import filebus
    bus = filebus.open_bus(lead / "ws" / "bus")
    tid = bus.send(name, sender="lead", kind="loom.task", summary="t", body="", data={"prompt": "p"},
                   meta={"reply_to": "lead"})["id"]
    ll.mkdir_private(ll._wdir())
    (ll._wdir() / f"{name}.json").write_text(json.dumps(
        {"name": name, "class": "weak", "model": model, "job": f"loom-{name}", "started": 0.0}))
    return bus, tid


def _result(bus, tid, code, usage_d, body="ok"):
    return bus.send("lead", sender="x", kind="loom.result", summary="r", body=body,
                    data={"request": tid, "exit_code": code, "usage": usage_d}, meta={"corr": tid})


def test_enforce_files_usage_once_including_interrupted(lead):
    bus, tid = _fake_worker(lead, "u1")
    _result(bus, tid, 130, {"input_tokens": 7})  # interrupted, but the tokens were spent
    _result(bus, "none", 0, {})  # zero tokens: nothing to file
    for _ in range(3):
        ll.enforce()
    ll.collect()
    recs = [r for r in usage.records() if r["agent"] == "u1"]
    assert len(recs) == 1 and recs[0]["run"] == tid and recs[0]["tokens"]["input"] == 7


def test_interrupted_then_resumed_tokens_are_both_filed(lead):
    bus, tid = _fake_worker(lead, "u2")
    _result(bus, tid, 130, {"input_tokens": 7})
    _result(bus, tid, 0, {"input_tokens": 5})  # the resumed turn replaces the interrupted one in the deduped view
    for _ in range(2):
        ll.enforce()
    assert sorted(r["tokens"]["input"] for r in usage.records() if r["agent"] == "u2") == [5, 7]


def test_send_is_busy_while_a_steer_is_unacked(lead, monkeypatch):
    bus, tid = _fake_worker(lead, "sb")
    _result(bus, tid, 0, {})
    monkeypatch.setattr(ll, "_alive", lambda w: True)  # no process: nobody acks the steer
    _result(bus, ll.send("sb", "x"), 0, {})  # idle: every task has its result
    ll.steer("sb", "go")  # at a boundary this starts a turn that has no task row
    with pytest.raises(ll.LeadError, match="busy"):
        ll.send("sb", "y")
    assert ll.send("sb", "y", queue=True)


def test_result_body_from_blob(lead):
    bus, tid = _fake_worker(lead, "b1")
    _result(bus, tid, 0, {}, body="x" * 300_000)
    (row,) = ll.collect(["b1"])
    assert len(row["result"]) == 300_000


def test_partial_class_overlay_keeps_local_sealed(lead):
    (lead / "ws" / "loom-policy.json").write_text(json.dumps({"classes": {"local": {"max_turns": 40}}}))
    loc = ll.load_policy()["classes"]["local"]
    assert loc["max_turns"] == 40 and loc["egress"] is False and loc["retries"] == 1


def test_default_classes_do_not_retry_interrupted(lead):
    pol = ll.load_policy()["classes"]
    assert pol["weak"]["retry_on"] == [] and pol["local"]["retry_on"] == []  # retry is opt-in


def test_max_usd_without_max_wall_gets_default_wall(lead):
    argv = ll.serve_argv("x", {"egress": True, "max_usd": 1.0}, provider="mock")
    assert argv[argv.index("--max-wall") + 1] == ll._dur(ll.BUDGET_MAX_WALL)
    assert "--max-wall" not in ll.serve_argv("x", {"egress": True}, provider="mock")


def test_concurrent_sends_queue_one_task(lead, capsys):
    import threading
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    barrier, out = threading.Barrier(8), []

    def go():
        barrier.wait()
        try:
            out.append(ll.send("p1", "slow"))
        except ll.LeadError as e:
            out.append(e)
    ts = [threading.Thread(target=go) for _ in range(8)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert sum(isinstance(o, str) for o in out) == 1, out
    assert len(ll.tasks_of(filebus_open(lead), "p1", {}, True)) == 1


def test_worker_names_validated_before_any_job(lead):
    for bad in (".bad", "lead", "ALL", "a/b", "x" * 65):
        with pytest.raises(ll.LeadError):
            ll.start_worker(bad)
    assert not (lead / "ws" / "loom-workers").exists() or not list((lead / "ws" / "loom-workers").iterdir())


def test_stale_live_session_is_not_a_started_worker(lead, monkeypatch):
    from nexus_lite import filebus
    bus = filebus.open_bus(lead / "ws" / "bus")
    bus.register("s1", agent={"kind": "loom"}, pid=1)  # the crashed predecessor: sess file still `live`
    assert bus.read_session("s1")["live"]
    dead = lead / "dead"
    dead.write_text("#!/bin/sh\nexit 2\n")
    dead.chmod(0o755)
    monkeypatch.setenv("LOOM_BIN", str(dead))
    with pytest.raises(ll.LeadError, match="exited at startup"):
        ll.start_worker("s1", startup_timeout=5)


PRICES = {"version": 1, "models": {"m": {"input": 1e6, "output": 0, "cache_read": 0, "cache_write": 0}}}


def _busy_worker(lead, capsys, name, cls=None, retry=None):
    """A live worker (model `m`, USD 1 per token) holding a `slow` turn, and that turn's task id."""
    if cls:
        (lead / "ws" / "loom-policy.json").write_text(json.dumps({"classes": {"capped": cls}}))
    (lead / "ws" / "prices.json").write_text(json.dumps(PRICES))
    args = ["--class", "capped"] if cls else []
    assert run(capsys, "workers", "start", name, "--provider", "mock", "--model", "m", *args)[0] == 0
    assert run(capsys, "send", name, "slow")[0] == 0
    t0 = time.monotonic()
    while ll._inflight(name) is None and time.monotonic() - t0 < 20:
        time.sleep(0.05)
    bus = filebus_open(lead)
    return bus, ll.tasks_of(bus, name, {}, True)[0]["task"]


def _stops(bus, name):
    return [m for m in (bus.read_message(name, i) for i in bus.list_ids(name)) if m and m["kind"] == "loom.stop"]


def test_budget_stop_sent_once(lead, capsys):
    bus, tid = _busy_worker(lead, capsys, "c2", {"egress": True, "max_usd": 0.5})
    _result(bus, tid, 0, {"input_tokens": 1})  # 1 USD > max_usd 0.5; the busy worker ignores the stop for now
    assert ll.enforce() == ["stop c2 (budget)"]
    assert ll._stop_sent(bus, ll.load_worker("c2"))
    assert ll.enforce() == [] and ll.enforce() == []
    assert len(_stops(bus, "c2")) == 1


def test_global_usage_budget_stops_worker(lead, capsys):
    bus, tid = _busy_worker(lead, capsys, "g2")
    usage.set_budget(0.5)
    _result(bus, tid, 0, {"input_tokens": 1})  # filed by enforce itself, never by `loom serve`
    assert ll.enforce() == ["stop g2 (budget)"] and ll.enforce() == []
    assert len(_stops(bus, "g2")) == 1


def test_send_files_usage_before_budget_check(lead, capsys):
    bus, tid = _busy_worker(lead, capsys, "g3")
    usage.set_budget(0.5)
    _result(bus, tid, 0, {"input_tokens": 1})
    with pytest.raises(ll.LeadError, match="budget"):
        ll.send("g3", "more", queue=True)


def test_retry_on_resends_origin_task(lead, capsys):
    (lead / "ws" / "loom-policy.json").write_text(json.dumps(
        {"classes": {"capped": {"egress": True, "retries": 1, "retry_on": [0]}}}))
    assert run(capsys, "workers", "start", "r1", "--class", "capped", "--provider", "mock")[0] == 0
    assert run(capsys, "send", "r1", "hi")[0] == 0
    assert run(capsys, "wait", "r1", "--timeout", "30")[0] == 0
    rows = ll.tasks_of(filebus_open(lead), "r1", ll._results(ll._inbox(filebus_open(lead), "lead")), True)
    assert len(rows) == 2 and rows[0]["origin"] == rows[1]["origin"] == rows[0]["task"]
    assert all(r["status"] == "ok" for r in rows)  # first retried once, the retry's ok is not retried again


def test_inject_reaches_worker(lead, capsys):
    assert run(capsys, "workers", "start", "i1", "--provider", "mock")[0] == 0
    mid = ll.inject("i1", "remember this")
    bus = filebus_open(lead)
    m = bus.read_message("i1", mid)
    assert m["kind"] == "loom.inject" and m["data"]["messages"][0]["content"] == "remember this"
    with pytest.raises(ll.LeadError):
        ll.inject("nobody", "x")


def test_restart_same_name_after_crash(lead):
    first = ll.start_worker("k1", provider="mock")
    assert ll.stop_worker("k1", kill=True) == "killed"
    again = ll.start_worker("k1", provider="mock")
    assert again["started"] > first["started"] and ll._alive(again)


def test_start_on_running_worker_does_not_kill_it(lead):
    first = ll.start_worker("a1", provider="mock")
    again = ll.start_worker("a1", provider="mock", startup_timeout=0.3)  # would time out and stop it if it waited
    assert again["started"] == first["started"] and ll._alive(ll.load_worker("a1"))


def test_trailing_newline_name_rejected(lead):
    with pytest.raises(ll.LeadError):
        ll.start_worker("w1\n")


def test_loom_help_lists_only_real_subcommands(capsys):
    with pytest.raises(SystemExit):
        main(["loom", "--help"])
    out = capsys.readouterr().out
    assert "trace" not in out.split("loom operations")[0]
    for sub in ("workers", "send", "inject", "wait", "collect", "install"):
        assert sub in out


def _claim(name="p1"):
    return f"loom:send:{name}"


def test_claim_released_after_error(lead, capsys):
    from nexus_lite.store import SqliteStore
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    ll.send("p1", "slow")
    with pytest.raises(ll.LeadError, match="busy"):
        ll.send("p1", "again")
    assert SqliteStore().get(_claim()) is None


def test_stale_claim_is_reclaimed(lead, capsys, monkeypatch):
    from nexus_lite.store import SqliteStore
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    SqliteStore().set(_claim(), "dead-holder", nx=True, ttl=0.2)
    monkeypatch.setattr(ll, "SEND_CLAIM_TTL", 0.2)
    assert isinstance(ll.send("p1", "x"), str)


def test_live_claim_times_out(lead, capsys, monkeypatch):
    from nexus_lite.store import SqliteStore
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    SqliteStore().set(_claim(), "other", nx=True, ttl=60)
    monkeypatch.setattr(ll, "SEND_CLAIM_TTL", 0.1)
    with pytest.raises(ll.LeadError, match="holds the claim"):
        ll.send("p1", "x")
    assert SqliteStore().get(_claim()) == "other"  # not the owner: never freed


def test_lost_claim_does_not_send(lead, capsys, monkeypatch):
    from nexus_lite.store import SqliteStore
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    real = ll.tasks_of

    def steal(*a, **k):  # the claim expires and another sender takes it mid critical section
        if SqliteStore().get(_claim()):  # only inside the critical section
            SqliteStore().set(_claim(), "thief")
        return real(*a, **k)
    monkeypatch.setattr(ll, "tasks_of", steal)
    with pytest.raises(ll.LeadError, match="claim lost"):
        ll.send("p1", "x")
    assert SqliteStore().get(_claim()) == "thief"  # owner-checked release left it alone
    assert ll.tasks_of(filebus_open(lead), "p1", {}, True) == []


def test_send_refuses_past_class_max_usd(lead, capsys):
    (lead / "ws" / "loom-policy.json").write_text(json.dumps({"classes": {"capped": {"egress": True, "max_usd": 0.5}}}))
    (lead / "ws" / "prices.json").write_text(json.dumps(PRICES))
    assert run(capsys, "workers", "start", "p1", "--provider", "mock", "--model", "m", "--class", "capped")[0] == 0
    usage.record("p1", "t0", "m", {"input_tokens": 1})  # USD 1 per token > max_usd 0.5
    with pytest.raises(ll.LeadError, match="max_usd"):
        ll.send("p1", "x")


@pytest.mark.parametrize("verb", ["followup", "queue", "steer"])
def test_every_turn_starting_verb_passes_the_budget_gate(lead, capsys, verb):
    (lead / "ws" / "loom-policy.json").write_text(json.dumps({"classes": {"capped": {"egress": True, "max_usd": 0.5}}}))
    (lead / "ws" / "prices.json").write_text(json.dumps(PRICES))
    assert run(capsys, "workers", "start", "p1", "--provider", "mock", "--model", "m", "--class", "capped")[0] == 0
    usage.record("p1", "t0", "m", {"input_tokens": 1})  # USD 1 per token > max_usd 0.5
    call = {"followup": lambda: ll.followup("p1", "x"), "queue": lambda: ll.send("p1", "x", queue=True),
            "steer": lambda: ll.steer("p1", "x")}[verb]
    with pytest.raises(ll.LeadError, match="max_usd"):
        call()
    assert filebus_open(lead).list_ids("p1") == []  # nothing was sent


def test_followup_and_queued_send_hold_the_send_claim(lead, capsys, monkeypatch):
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    from nexus_lite.store import SqliteStore
    SqliteStore().set(_claim(), "thief", ttl=60)
    monkeypatch.setattr(ll, "SEND_CLAIM_TTL", 0.2)
    for call in (lambda: ll.followup("p1", "x"), lambda: ll.send("p1", "x", queue=True)):
        with pytest.raises(ll.LeadError, match="claim"):
            call()
    assert SqliteStore().get(_claim()) == "thief"


def test_steer_turn_usage_is_filed(lead, capsys):
    assert run(capsys, "workers", "start", "s1", "--provider", "mock", "--model", "m")[0] == 0
    bus = filebus_open(lead)
    sid = ll.steer("s1", "go")
    bus.send("lead", sender="s1", kind="loom.result", summary="r", body="ok",  # the turn a boundary steer started
             data={"request": sid, "exit_code": 0, "usage": {"input_tokens": 9}}, meta={"corr": sid})
    ll.enforce()
    ll.enforce()
    assert [r["run"] for r in usage.records() if r["agent"] == "s1"] == [sid]


def test_multiprocess_sends_queue_one_task(lead, capsys):
    import subprocess
    assert run(capsys, "workers", "start", "p1", "--provider", "mock")[0] == 0
    code = ("import sys, time\nfrom nexus_lite import loom_lead as ll\n"
            "time.sleep(max(0, float(sys.argv[1]) - time.time()))\n"
            "try:\n    print('OK', ll.send('p1', 'slow'))\nexcept ll.LeadError as e:\n    print('ERR', e)\n")
    go = str(time.time() + 3)
    ps = [subprocess.Popen([sys.executable, "-c", code, go], stdout=subprocess.PIPE, text=True,
                         env={**os.environ, "PYTHONPATH": REPO})
          for _ in range(4)]
    got = [p.communicate(timeout=60)[0].strip() for p in ps]
    assert sum(g.startswith("OK") for g in got) == 1, got
    assert len(ll.tasks_of(filebus_open(lead), "p1", {}, True)) == 1


def test_steer_and_followup_envelopes(lead, capsys):
    assert run(capsys, "workers", "start", "sf", "--provider", "mock")[0] == 0
    bus = filebus_open(lead)
    sid = ll.steer("sf", "go left")
    m = bus.read_message("sf", sid)
    assert m["kind"] == "loom.steer" and m["data"] == {"prompt": "go left"} and m["meta"]["reply_to"] == "lead"
    tid = ll.send("sf", "slow")
    fid = ll.followup("sf", "then this")  # a busy worker does not refuse a follow-up
    m = bus.read_message("sf", fid)
    assert m["kind"] == "loom.followup" and m["data"] == {"prompt": "then this"} and m["meta"]["reply_to"] == "lead"
    rows = ll.collect(["sf"])
    assert [r["task"] for r in rows] == [tid, fid] and rows[1]["prompt"] == "then this"  # steer has no task row
    with pytest.raises(ll.LeadError):
        ll.followup("nobody", "x")
    assert run(capsys, "steer", "sf", "via cli")[0] == 0
    assert run(capsys, "followup", "sf", "via cli too")[0] == 0


# ---- #84 round 2: a lead worker's child gets only its provider's keys, not the lead's whole environment
_ALL_KEYS = {k: f"val-{k.lower()}-9f3" for k in (
    "ANTHROPIC_API_KEY", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "NEXUS_ANTHROPIC_API_KEY",
    "TYPESAFE_API_KEY", "AWS_SECRET_ACCESS_KEY", "MY_SECRET")}



def _dump_env_loom(lead, monkeypatch):
    """LOOM_BIN = a shim that records its environment's names, then runs the fake loom."""
    real = lead / "loom"
    shim = lead / "loom-shim"
    shim.write_text(f'#!{sys.executable}\nimport os, sys, json\n'
                    f'json.dump(sorted(os.environ), open({str(lead / "child-env.json")!r}, "w"))\n'
                    f'os.execv({str(real)!r}, [{str(real)!r}] + sys.argv[1:])\n')
    shim.chmod(shim.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("LOOM_BIN", str(shim))
    for k, v in _ALL_KEYS.items():
        monkeypatch.setenv(k, v)
    return lead / "child-env.json"


def test_ollama_lead_worker_child_env_has_no_cloud_keys(lead, monkeypatch, capsys):
    out = _dump_env_loom(lead, monkeypatch)
    assert run(capsys, "workers", "start", "wo", "--provider", "ollama")[0] == 0
    names = set(json.loads(out.read_text()))
    assert not names & set(_ALL_KEYS), names & set(_ALL_KEYS)
    assert "PATH" in names and "HOME" in names
    from nexus_lite import jobs
    mj = (jobs._dir(ll._job("wo"), None) / "meta.json").read_text()
    assert not any(v in mj for v in _ALL_KEYS.values())  # meta.json holds key names at most, never values


def test_anthropic_lead_worker_child_env_has_only_anthropic_keys(lead, monkeypatch, capsys):
    out = _dump_env_loom(lead, monkeypatch)
    assert run(capsys, "workers", "start", "wa", "--provider", "anthropic")[0] == 0
    names = set(json.loads(out.read_text()))
    cloud = set(_ALL_KEYS) - {"MY_SECRET"}
    assert names & cloud <= {"ANTHROPIC_API_KEY", "NEXUS_ANTHROPIC_API_KEY"} and "ANTHROPIC_API_KEY" in names
    assert "MY_SECRET" not in names and "AWS_SECRET_ACCESS_KEY" not in names
