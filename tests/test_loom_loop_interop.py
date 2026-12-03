"""Python <-> Go interop contract for loom loop mode, against a REAL `loom serve` (offline `mock` provider).

Skipped unless a loom binary that reports `loop_mode` in `capabilities --json` is found (LOOM_BIN, else PATH).
`loom serve` itself is the Go side of the file bus, so no Go toolchain or probe binary is needed: a message the
Python writer produced must be decoded by Go, and the Go replies must be readable by the Python bus layer.
Spec: docs/specs/file-bus.md sections 13 and 14.
"""
import hashlib
import json
import re
import subprocess
import threading
import time
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nexus_lite import filebus
from nexus_lite.loom import LoomAdapter, find_loom, probe

LOOM = find_loom()
_PR = probe(LOOM) if LOOM else None
pytestmark = pytest.mark.skipif(
    not (_PR and _PR.available and isinstance((_PR.capabilities or {}).get("loop_mode"), dict)),
    reason="no loom binary with loop_mode (set LOOM_BIN or add to PATH)")

ID_RE = re.compile(r"^m[0-9]{13}-[0-9a-f]{8}-[0-9]{6}$")
T = 30  # generous upper bound for any single wait (replies normally take milliseconds)


@pytest.fixture
def serve(tmp_path):
    loops = []

    def make(name="L1", **opts):
        (tmp_path / "ws").mkdir(exist_ok=True)
        opts.setdefault("provider", "mock")
        opts.setdefault("workspace", tmp_path / "ws")
        loop = LoomAdapter(bin=LOOM).serve(tmp_path / "bus", name, **opts)
        loops.append(loop)
        return loop.start()

    yield make
    for lp in loops:
        lp.close()


def test_session_file_is_readable_by_python(serve, tmp_path):
    loop = serve()
    s = filebus.open_bus(tmp_path / "bus").read_session("L1")
    assert s["live"] and s["status"] == "live"
    assert s["agent"]["kind"] == "loom" and s["agent"]["loop_mode"] == 1


def test_task_result_contract_and_cursor(serve, tmp_path):
    loop = serve()
    t = loop.task("héllo wörld ☃ 한글", timeout=T)
    assert t.ok and t.status == "ok" and t.exit_code == 0
    d = t.data
    assert d["request"] == t.message_id and ID_RE.match(t.message_id)
    assert isinstance(d["turns"], int) and isinstance(d["usage"], dict) and "trace" in d
    assert t.body  # the turn's output text
    bus = filebus.open_bus(tmp_path / "bus")
    assert bus.read_cursor("L1", None)["hwm"] >= t.message_id  # loom acked the task on cursor L1/_default
    # the reply file itself: sender, corr, id grammar, v=1
    rep = [m for m in (bus.read_message("L1-host", i) for i in bus.list_ids("L1-host")) if m["kind"] == "loom.result"]
    assert len(rep) == 1 and rep[0]["v"] == 1 and rep[0]["sender"] == "L1"
    assert rep[0]["meta"]["corr"] == t.message_id and ID_RE.match(rep[0]["id"])
    # unicode survives Python writer -> Go reader -> persistent context -> extract
    ctx = loop.extract("context", timeout=T)
    assert "héllo wörld ☃ 한글" in json.dumps(ctx.obj, ensure_ascii=False)


def test_reply_to_and_prompt_alias(serve, tmp_path):
    loop = serve()
    bus = loop._bus
    rid = bus.send("L1", sender=loop.host, kind="loom.prompt", summary="s", body="", data={"prompt": "alias"},
                   meta={"reply_to": "other"})["id"]
    bus.notify("L1", rid)
    deadline = time.monotonic() + T
    got = []
    while not got and time.monotonic() < deadline:
        got = [m for m in (bus.read_message("other", i) for i in bus.list_ids("other")) if m and m["kind"] == "loom.result"]
        loop._waiter.wait(0.2)
    assert got and got[0]["meta"]["corr"] == rid and got[0]["data"]["request"] == rid


def test_inject_then_extract_context_and_summary(serve):
    loop = serve()
    loop.inject("INJECTED-MARKER-42")
    assert loop.task("next turn", timeout=T).ok
    ctx = loop.extract("context", timeout=T)
    assert ctx.schema == "loom.context.v1" and "INJECTED-MARKER-42" in json.dumps(ctx.obj)
    assert ctx.sha256 == hashlib.sha256(ctx.path.read_bytes()).hexdigest()
    summ = loop.extract("summary", timeout=T)
    assert summ.schema == "loom.summary.v1" and isinstance(summ.obj["summary"], str)
    assert loop.unclaimed == []


@pytest.mark.xfail(strict=False, reason="loom serve handleTask falls back to the inline body only and ignores "
                   "body_ref, so a >256 KiB body is rejected as an empty prompt (loom-side gap)")
def test_large_body_via_body_ref_is_read_by_go(serve):
    """Python writes a >256 KiB body as blob + body_ref (body null); an empty prompt makes loom use the body."""
    loop = serve()
    big = "A" * (300 * 1024)
    rid = loop._send("loom.task", {"prompt": ""}, body=big)
    assert loop._await(rid, T)["data"]["exit_code"] == 0
    assert "A" * 4096 in json.dumps(loop.extract("context", timeout=T).obj)


def test_wake_up_path_beats_polling(serve):
    """Both sides rescan only every 30 s, so a prompt round trip proves the datagram wake-up works both ways."""
    loop = serve(poll_interval=30, rescan=30)
    t0 = time.monotonic()
    assert loop.task("ping", timeout=20).ok
    assert time.monotonic() - t0 < 10


def test_resume_without_checkpoint_is_harness_error_and_loop_continues(serve):
    loop = serve()
    r = loop.resume(timeout=T)
    assert (r.status, r.exit_code) == ("harness_or_policy_error", 2)
    assert r.data["status"] == "harness_error" and r.data.get("reason")
    assert loop.task("still alive", timeout=T).ok


def test_job_events_reach_python(serve, tmp_path):
    loop = serve()
    assert loop.task("register the requester", timeout=T).ok  # job events go to the last requester
    jobs = tmp_path / "ws" / ".loom" / "jobs"
    jobs.mkdir(parents=True, exist_ok=True)
    sleeper = subprocess.Popen(["sleep", "5"])
    jid = "job-ab12cd34ef56"

    def write(status, code=None):
        rec = {"job_id": jid, "argv": ["sleep", "5"], "pid": sleeper.pid, "status": status, "detached": True,
               "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        if code is not None:
            rec.update(exit_code=code, ended=rec["started"])
        tmp = jobs / ".tmpjob"
        tmp.write_text(json.dumps(rec))
        tmp.replace(jobs / f"{jid}.json")

    def verdicts():
        return [j["verdict"] for j in loop.jobs if j.get("job_id") == jid]

    def until(want):
        end = time.monotonic() + T
        while time.monotonic() < end and want not in verdicts():
            loop.poll(0.5)
        return verdicts()

    try:
        write("running")
        assert until("RUNNING")
        write("exited", 7)
        assert until("FAIL")[:2] == ["RUNNING", "FAIL"]
    finally:
        sleeper.kill()
        sleeper.wait()
    d = [j for j in loop.jobs if j["verdict"] == "FAIL"][0]
    assert d["rc"] == 7 and d["supervisor"] == "loom" and d["run_dir"] == f".loom/jobs/{jid}.json"
    assert isinstance(d["ts"], float)


def test_stop_unregisters_and_leaves_later_messages_unacked(serve, tmp_path):
    loop = serve()
    assert loop.task("one", timeout=T).ok
    assert loop.stop("done", timeout=T) == 0
    assert "stopped" in [s.get("state") for s in loop.states]
    bus = filebus.open_bus(tmp_path / "bus")
    assert bus.read_session("L1")["status"] != "live"
    late = bus.send("L1", sender="L1-host", kind="loom.task", summary="late", body="", data={"prompt": "late"})["id"]
    time.sleep(0.5)  # nobody is serving: it must stay owed
    assert bus.unacked_ids("L1") == [late]


def test_max_turns_budget_exhaustion(serve):
    loop = serve(max_turns=1)
    assert loop.task("first", timeout=T).ok
    t = loop.task("second", timeout=T)
    assert (t.status, t.exit_code) == ("budget", 4)
    loop.poll()
    assert [s for s in loop.states if s.get("state") == "exiting"][-1]["reason"] == "budget_exhausted"


def test_idle_timeout_exits_zero(serve):
    loop = serve(idle_timeout=1)
    assert loop.task("who to tell", timeout=T).ok  # the reply target for loom.state is the last requester
    assert loop._proc.wait(T) == 0
    loop.poll()
    assert [s for s in loop.states if s.get("state") == "exiting"][-1]["reason"] == "idle_timeout"


def test_newer_bus_major_is_refused_by_go(tmp_path):
    bus = tmp_path / "bus"
    bus.mkdir()
    (bus / "VERSION").write_text(json.dumps(
        {"format": "nexus.filebus", "version": 2, "minor": 0, "skew_window_ms": 300000, "created": 1.0}))
    p = subprocess.run([LOOM, "serve", "--bus-dir", str(bus), "--name", "X", "--provider", "mock"],
                       capture_output=True, text=True, timeout=T, stdin=subprocess.DEVNULL)
    assert p.returncode == 2 and "unsupported" in p.stderr


def test_minor_bump_and_unknown_keys_are_accepted_by_go(serve, tmp_path):
    bus = tmp_path / "bus"
    bus.mkdir()
    (bus / "VERSION").write_text(json.dumps({"format": "nexus.filebus", "version": 1, "minor": 7,
                                             "skew_window_ms": 300000, "created": 1.0, "future": {"k": 1}}))
    assert serve().task("hello", timeout=T).ok


# ---- loom.steer / loom.followup (loom >= v0.6.1) and the lead protocol on top of them -------------
# The `mock` provider answers in one model call and never blocks, so the in-turn tests below use a stdlib loopback
# stub of the Ollama chat API (OLLAMA_HOST) that holds the first model call open and answers it with a tool call.
_KINDS = ((_PR.capabilities or {}).get("loop_mode") or {}).get("kinds", (_PR.capabilities or {}).get("kinds", [])) if _PR and _PR.available else []
needs_steer = pytest.mark.skipif(
    not {"loom.steer", "loom.followup"} <= set(_KINDS),
    reason="loom binary lacks loom.steer / loom.followup (needs v0.6.1)")


def _results(bus, host="L1-host"):
    return [m for m in (bus.read_message(host, i) for i in bus.list_ids(host)) if m and m["kind"] == "loom.result"]


@needs_steer
def test_steer_at_a_boundary_starts_a_turn_and_is_in_the_context(serve, tmp_path):
    loop = serve()
    assert loop.task("warm up", timeout=T).ok
    sid = loop._send("loom.steer", {"prompt": "STEER-MARKER-7 prefer the second file"})
    rec = loop._await(sid, T)
    assert not isinstance(rec, tuple), rec
    assert rec["kind"] == "loom.result" and rec["data"]["request"] == sid and rec["data"]["exit_code"] == 0
    assert rec["meta"]["corr"] == sid and ID_RE.match(rec["id"])
    assert "STEER-MARKER-7" in json.dumps(loop.extract("context", timeout=T).obj)
    assert filebus.open_bus(tmp_path / "bus").unacked_ids("L1") == []  # the steer was acked after its turn


@needs_steer
def test_steer_body_is_the_prompt_when_data_prompt_is_absent(serve):
    loop = serve()
    sid = loop._send("loom.steer", {}, body="BODY-STEER-9")
    rec = loop._await(sid, T)
    assert not isinstance(rec, tuple) and rec["data"]["exit_code"] == 0
    assert "BODY-STEER-9" in json.dumps(loop.extract("context", timeout=T).obj)


@needs_steer
def test_followup_yields_a_second_result_after_the_first(serve, tmp_path):
    loop = serve()
    tid = loop._send("loom.task", {"prompt": "FIRST-PROMPT"})
    fid = loop._send("loom.followup", {"prompt": "FOLLOWUP-PROMPT"})
    assert tid < fid
    first, second = loop._await(tid, T), loop._await(fid, T)
    assert not isinstance(first, tuple) and not isinstance(second, tuple), (first, second)
    for rec, rid in ((first, tid), (second, fid)):
        assert rec["kind"] == "loom.result" and rec["meta"]["corr"] == rid
        assert rec["data"]["request"] == rid and rec["data"]["exit_code"] == 0
    assert first["id"] < second["id"]  # the follow-up ran as the next user turn
    assert second["data"]["user_turn"] == first["data"]["user_turn"] + 1
    ctx = json.dumps(loop.extract("context", timeout=T).obj)
    assert ctx.index("FIRST-PROMPT") < ctx.index("FOLLOWUP-PROMPT")
    assert len(_results(filebus.open_bus(tmp_path / "bus"))) == 2


class _Ollama:
    """Loopback Ollama stub: call 1 blocks until `release`, then asks for a `list_dir` tool call; later calls answer."""

    def __init__(self):
        self.calls, self.entered, self.release = [], threading.Event(), threading.Event()
        stub = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                stub.calls.append(req["messages"])
                n = len(stub.calls)
                if n == 1:
                    stub.entered.set()
                    stub.release.wait(T)
                msg = ({"role": "assistant", "content": "", "tool_calls": [
                    {"function": {"name": "list_dir", "arguments": {"path": "."}}}]} if n == 1
                       else {"role": "assistant", "content": f"answer-{n}"})
                out = json.dumps({"model": "stub", "message": msg, "done": True, "done_reason": "stop",
                                  "prompt_eval_count": 10, "eval_count": 5}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "127.0.0.1:%d" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.release.set()
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def ollama(monkeypatch):
    stub = _Ollama()
    monkeypatch.setenv("OLLAMA_HOST", stub.url)
    yield stub
    stub.close()


@needs_steer
def test_steer_in_a_tool_call_reaches_the_next_model_call(serve, tmp_path, ollama):
    loop = serve(provider="ollama", model="stub")
    tid = loop._send("loom.task", {"prompt": "START"})
    assert ollama.entered.wait(T)  # the turn is inside its first model call
    sid = loop._send("loom.steer", {"prompt": "STEER-IN-TURN use the other file"})
    time.sleep(0.5)  # let serve poll the steer while the call is open
    ollama.release.set()
    rec = loop._await(tid, T)
    assert not isinstance(rec, tuple) and rec["data"]["exit_code"] == 0
    assert len(ollama.calls) == 2 and "STEER-IN-TURN" in json.dumps(ollama.calls[1])  # before the second model call
    assert "STEER-IN-TURN" not in json.dumps(ollama.calls[0])
    bus = filebus.open_bus(tmp_path / "bus")
    assert [m["meta"]["corr"] for m in _results(bus)] == [tid]  # one result: the steer has none of its own
    end = time.monotonic() + T  # the steer is acked once the context holding it is written, just after the result
    while bus.unacked_ids("L1") and time.monotonic() < end:
        time.sleep(0.1)
    assert bus.unacked_ids("L1") == [] and sid not in [m["meta"]["corr"] for m in _results(bus)]
    trace = Path(rec["data"]["trace"])
    trace = trace if trace.is_absolute() else tmp_path / "bus" / trace
    notices = [e for e in map(json.loads, trace.read_text().splitlines()) if e.get("t") == "turn_notice"]
    assert [(e["kind"], e["count"]) for e in notices] == [("steer", 1)]


@needs_steer
def test_followup_sent_mid_turn_yields_a_second_result(serve, tmp_path, ollama):
    loop = serve(provider="ollama", model="stub")
    tid = loop._send("loom.task", {"prompt": "FIRST"})
    assert ollama.entered.wait(T)
    fid = loop._send("loom.followup", {"prompt": "FOLLOW-MID-TURN"})
    ollama.release.set()
    first, second = loop._await(tid, T), loop._await(fid, T)
    assert not isinstance(first, tuple) and not isinstance(second, tuple), (first, second)
    assert second["data"]["user_turn"] == first["data"]["user_turn"] + 1 and first["id"] < second["id"]
    assert "FOLLOW-MID-TURN" not in json.dumps(ollama.calls[1])  # not injected into the running turn
    assert "FOLLOW-MID-TURN" in json.dumps(ollama.calls[-1])  # it ran as the next user turn
    assert [m["meta"]["corr"] for m in _results(filebus.open_bus(tmp_path / "bus"))] == [tid, fid]


@pytest.fixture
def lead(tmp_path, monkeypatch):
    from nexus_lite import loom_lead as ll
    monkeypatch.setenv("LOOM_BIN", str(LOOM))
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "litews"))
    monkeypatch.delenv("NEXUS_BUS_DIR", raising=False)
    (tmp_path / "litews").mkdir()
    yield ll
    ll.cli_main(["workers", "stop", "--all", "--kill"])


@needs_steer
def test_lead_followup_steer_collect_and_dedupe(lead, tmp_path):
    ll = lead
    ll.start_worker("w1", provider="mock", workspace=tmp_path)
    tid = ll.send("w1", "LEAD-FIRST")
    fid = ll.followup("w1", "LEAD-SECOND")  # not refused as busy even while LEAD-FIRST is unanswered
    assert ll.wait(["w1"], timeout=T, policy=False)
    rows = ll.collect(["w1"])
    assert [(r["task"], r["status"]) for r in rows] == [(tid, "ok"), (fid, "ok")]
    assert all(r["result"] for r in rows) and rows[0]["rid"] < rows[1]["rid"]
    # a steer has no row of its own: its turn's result is keyed by the steer id and collect ignores it
    sid = ll.steer("w1", "LEAD-STEER")
    bus = ll._bus()
    end = time.monotonic() + T
    while time.monotonic() < end and sid not in ll._results(ll._inbox(bus, ll.LEAD, False)):
        time.sleep(0.1)
    assert sid in ll._results(ll._inbox(bus, ll.LEAD, False))
    assert [r["task"] for r in ll.collect(["w1"])] == [tid, fid]
    # an extra result for the same request (re-run turn) does not replace the first
    dup = bus.send(ll.LEAD, sender="w1", kind="loom.result", summary="dup", body="LATE-DUPLICATE",
                   data={"request": fid, "status": "ok", "exit_code": 0}, meta={"corr": fid})
    assert dup["id"]
    collected = ll.collect(["w1"])
    assert len(collected) == 2
    again = {r["task"]: r for r in collected}
    assert len(again) == 2 and again[fid]["result"] != "LATE-DUPLICATE" and again[fid]["rid"] == rows[1]["rid"]
    # the worker is gone: the verbs refuse
    ll.stop_worker("w1", grace=T)
    for verb in (ll.steer, ll.followup):
        with pytest.raises(ll.LeadError):
            verb("w1", "x")
