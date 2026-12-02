"""nexus-lite owner send|pull|presence against a local stub of the hub's agent API. Never the live hub."""
import json
import socket
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from nexus_lite import filebus, owner
from nexus_lite._db import get_bus_dir
from nexus_lite.memory import mtm
from nexus_lite.store import SqliteStore

TOKEN = "tok-SECRET-0123456789abcdef"


class Hub:
    """The four agent endpoints, in memory. `fail_next` makes the next N requests answer 500 AFTER processing."""

    def __init__(self):
        self.messages = {}      # msg_id -> payload (idempotent)
        self.posts = 0
        self.replies = []       # [{seq, project, to_agent, kind, body, msg_id}]
        self.ack = 0
        self.acks = []
        self.presence = None
        self.auth = []
        self.fail_next = 0
        self.fail_ack = 0
        self.fail_get = 0
        self.long_poll = False
        self.queries = []       # raw query string of every GET /replies
        self.rooms = {}         # room id -> "open" | "closed"; only these rooms exist
        self.seated = True      # does this host+project hold a seat


@pytest.fixture
def hub(monkeypatch, tmp_path):
    state = Hub()

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _handle(self, method):
            state.auth.append(self.headers.get("Authorization"))
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n)) if n else {}
            if self.headers.get("Authorization") != "Bearer " + TOKEN:
                return self._send(401, {"error": "missing or wrong token"})
            path, _, query = self.path.partition("?")
            if (method, path) == ("POST", "/api/agent/messages"):
                state.posts += 1
                dup = body["msg_id"] in state.messages
                state.messages.setdefault(body["msg_id"], body)
                if state.fail_next:
                    state.fail_next -= 1
                    return self._send(500, {"error": "boom"})
                if "to_room" in body:       # the hub's room-post refusals are 400 with a reason
                    if body["kind"] != "dm" or len(body["body"]) > 4000:
                        return self._send(400, {"error": "only a plain 'dm' / at most 4000 chars"})
                    if body["to_room"] not in state.rooms:
                        return self._send(400, {"error": "unknown room '%s'" % body["to_room"]})
                    if state.rooms[body["to_room"]] == "closed":
                        return self._send(400, {"error": "room '%s' is closed" % body["to_room"]})
                    if not state.seated:
                        return self._send(400, {"error": "'h/proj' has no seat in room '%s'" % body["to_room"]})
                if body["kind"] not in ("dm", "owner.report", "owner.question", "owner.closed"):
                    return self._send(400, {"error": "bad kind"})
                return self._send(200, {"seq": len(state.messages), "duplicate": dup})
            if (method, path) == ("GET", "/api/agent/replies"):
                qs = urllib.parse.parse_qs(query)
                state.queries.append(query)
                after = int(qs["cursor"][0]) if "cursor" in qs else state.ack
                rows = [r for r in state.replies if r["seq"] > after]
                out = {"replies": rows, "cursor": rows[-1]["seq"] if rows else after}
                if state.long_poll and "wait" in qs:       # a long-poll hub says so; an older one ignores `wait`
                    out["wait"] = int(qs["wait"][0])
                if state.fail_get:
                    state.fail_get -= 1
                    return self._send(500, {"error": "get down"})
                return self._send(200, out)
            if (method, path) == ("POST", "/api/agent/ack"):
                if state.fail_ack:
                    state.fail_ack -= 1
                    return self._send(500, {"error": "ack down"})
                state.ack = max(state.ack, body["cursor"])
                state.acks.append(body["cursor"])
                return self._send(200, {"ack_cursor": state.ack})
            if (method, path) == ("POST", "/api/agent/presence"):
                state.presence = body
                return self._send(200, {"peers": len(body["peers"])})
            return self._send(404, {"error": "not found"})

        def do_GET(self):
            self._handle("GET")

        def do_POST(self):
            self._handle("POST")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    state.url = "http://127.0.0.1:%d" % srv.server_address[1]
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", state.url)
    monkeypatch.setenv("NEXUS_OWNER_HUB_TOKEN", TOKEN)
    monkeypatch.setenv("HOME", str(tmp_path))      # no real ~/.config/nexus/owner-hub-token
    monkeypatch.delenv("NEXUS_AGENT", raising=False)
    monkeypatch.delenv("NEXUS_OWNER_LEAD", raising=False)
    monkeypatch.setenv("NEXUS_OWNER_PROJECT", "proj")
    yield state
    srv.shutdown()
    srv.server_close()
    th.join(5)


def _free_port_url():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return "http://127.0.0.1:%d" % port


def _inbox(target):
    return [m for m in mtm.bus_read(target=target, limit=50) if m["target"] == target]   # ALL also shows in every inbox


def test_send_posts_with_bearer_and_fields(hub, capsys, monkeypatch):
    monkeypatch.setenv("NEXUS_AGENT", "builder")
    assert owner.cli_main(["send", "hello owner"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("sent ol-")
    (msg,) = hub.messages.values()
    assert msg["body"] == "hello owner" and msg["kind"] == "dm"
    assert msg["project"] == "proj" and msg["from_iid"] == "builder"
    assert hub.auth == ["Bearer " + TOKEN]
    assert SqliteStore().rows(owner._out()) == []


def test_send_report_plain_text_is_wrapped_and_json_kind_checked(hub, tmp_path):
    assert owner.cli_main(["send", "cycle done", "--kind", "owner.report"]) == 0
    body = json.loads(next(iter(hub.messages.values()))["body"])
    assert body["kind"] == "owner.report" and body["body"] == "cycle done"
    assert owner.cli_main(["send", "plain", "--kind", "owner.question"]) == 2      # needs --json
    f = tmp_path / "q.json"
    f.write_text(json.dumps({"kind": "owner.question", "qid": "q1", "question": "ok?", "options": [{"id": "y", "label": "y"}]}))
    assert owner.cli_main(["send", "--kind", "owner.question", "--json", str(f)]) == 0


def test_hub_down_queues_then_next_call_sends(hub, capsys, monkeypatch):
    hub.fail_next = 100
    assert owner.cli_main(["send", "first"]) == 0
    assert capsys.readouterr().out.startswith("queued ol-")
    assert owner.cli_main(["send", "second"]) == 0
    assert len(SqliteStore().rows(owner._out())) == 2
    hub.fail_next = 0
    assert owner.cli_main(["send", "third"]) == 0
    assert [m["body"] for m in hub.messages.values()] == ["first", "second", "third"]   # oldest first
    assert SqliteStore().rows(owner._out()) == []
    # a pull also flushes the queue
    hub.fail_next = 100
    owner.cli_main(["send", "fourth"])
    hub.fail_next = 0
    assert owner.cli_main(["pull"]) == 0
    assert "fourth" in [m["body"] for m in hub.messages.values()]


def test_idempotent_retry_same_msg_id(hub, capsys):
    hub.fail_next = 1      # the hub stores the message but its answer is lost (500)
    assert owner.cli_main(["send", "once"]) == 0
    assert capsys.readouterr().out.startswith("queued ol-")
    assert len(hub.messages) == 1 and len(SqliteStore().rows(owner._out())) == 1
    assert owner.cli_main(["send", "twice"]) == 0       # retries the queued one with the SAME msg_id
    assert hub.posts == 3 and len(hub.messages) == 2
    assert sorted(m["body"] for m in hub.messages.values()) == ["once", "twice"]
    assert SqliteStore().rows(owner._out()) == []


def test_refused_send_goes_to_dead_not_silently_lost(hub, capsys):
    res = owner.send("x")                                  # fine
    assert res["state"] == "sent"
    hub.messages.clear()
    store = SqliteStore()
    store.set(owner._out() + "ol-0000000000001-bad", json.dumps({"project": "p", "from_iid": "", "kind": "weird",
                                                           "body": "x", "msg_id": "ol-0000000000001-bad"}))
    owner.cli_main(["pull"])
    err = capsys.readouterr().err
    assert "dropped to owner/dead" in err
    assert store.rows(owner._out()) == [] and len(store.rows(owner._dead())) == 1


def test_pull_delivers_to_members_lead_and_all_then_acks_without_duplicates(hub, capsys):
    hub.replies = [
        {"seq": 1, "project": "proj", "to_agent": "builder", "kind": "dm", "body": "to builder", "msg_id": "r1"},
        {"seq": 2, "project": "proj", "to_agent": "gateway", "kind": "dm", "body": "to the lead", "msg_id": "r2"},
        {"seq": 3, "project": "proj", "to_agent": "*", "kind": "dm", "body": "all hands", "msg_id": "r3"},
        {"seq": 4, "project": "proj", "to_agent": "bad/name", "kind": "owner.answer",
         "body": json.dumps({"kind": "owner.answer", "qid": "q1", "text": "yes"}), "msg_id": "r4"},
    ]
    assert owner.cli_main(["pull"]) == 0
    assert "delivered 4" in capsys.readouterr().out
    (b,) = _inbox("builder")
    assert b["content"] == "to builder" and b["sender"] == "owner" and b["kind"] == "dm"
    lead = _inbox("lead")
    by_kind = {m["kind"]: m["content"] for m in lead}
    assert by_kind["dm"] == "to the lead"                                    # gateway -> lead
    assert json.loads(by_kind["owner.answer"])["qid"] == "q1"                # invalid name -> lead
    (a,) = _inbox("ALL")
    assert a["content"] == "[owner announcement] all hands"                  # * announcement
    assert hub.ack == 4 and hub.acks == [4]
    # a re-pull: nothing new, nothing twice
    assert owner.cli_main(["pull"]) == 0
    assert "delivered 0" in capsys.readouterr().out
    assert len(_inbox("builder")) == 1 and len(_inbox("lead")) == 2 and len(_inbox("ALL")) == 1


def test_pull_dedupes_when_the_ack_was_lost(hub, capsys):
    hub.replies = [{"seq": 1, "project": "proj", "to_agent": "builder", "kind": "dm", "body": "once", "msg_id": "r1"}]
    hub.fail_ack = 1
    assert owner.cli_main(["pull"]) == 2                    # ack failed: the hub will offer it again
    assert len(_inbox("builder")) == 1 and hub.ack == 0
    capsys.readouterr()
    assert owner.cli_main(["pull"]) == 0
    assert "delivered 0, duplicates 1" in capsys.readouterr().out
    assert len(_inbox("builder")) == 1 and hub.ack == 1


def test_pull_uses_the_stored_cursor_and_lead_option(hub):
    hub.replies = [{"seq": 5, "project": "proj", "to_agent": "gateway", "kind": "dm", "body": "x", "msg_id": "r5"}]
    assert owner.cli_main(["pull", "--lead", "planner"]) == 0
    assert len(_inbox("planner")) == 1
    assert SqliteStore().get(owner._cursor()) == "5"


def test_presence_lists_live_members_and_a_gateway_entry(hub, capsys):
    mtm.bus_register("builder")
    assert owner.cli_main(["presence"]) == 0
    peers = hub.presence["peers"]
    assert {"project": "proj", "iid": "", "kind": "gateway", "label": "lead"} in peers
    assert {"project": "proj", "iid": "builder", "kind": "session", "label": "builder"} in peers


def test_presence_sends_directory_matching_the_hub_contract(hub):
    """Presence also posts a `directory` with the hub's row keys, one per team member, metadata only."""
    mtm.bus_register("builder")
    assert owner.cli_main(["presence"]) == 0
    directory = hub.presence["directory"]
    assert [d["iid"] for d in directory] == ["builder"]
    d = directory[0]
    assert set(d) >= {"project", "iid", "provider", "model", "role", "agent", "main", "state", "last_seen"}
    assert d["project"] == "proj" and d["main"] is False and d["state"] == "unknown"
    assert isinstance(d["last_seen"], float)
    assert {p["iid"] for p in hub.presence["peers"] if p["kind"] == "session"} == {"builder"}
    assert "gateway" not in {d["role"] for d in directory}          # the lead gateway is no directory row


def test_presence_directory_is_posted_even_when_empty_and_for_only_members(hub):
    assert owner.cli_main(["presence", "--only", "--members", "a,b"]) == 0
    assert sorted(d["iid"] for d in hub.presence["directory"]) == ["a", "b"]
    assert all("last_seen" not in d for d in hub.presence["directory"])    # no session record, no heartbeat
    _send_as("owner")
    assert owner.cli_main(["presence"]) == 0
    assert hub.presence["directory"] == []                                   # an empty snapshot is still posted


def test_token_never_in_output_logs_or_store(hub, capsys, caplog, monkeypatch):
    caplog.set_level("DEBUG")
    hub.replies = [{"seq": 1, "project": "proj", "to_agent": "gateway", "kind": "dm", "body": "x", "msg_id": "r1"}]
    seen = []
    owner.cli_main(["send", "m"]); seen.append(capsys.readouterr())
    owner.cli_main(["pull"]); seen.append(capsys.readouterr())
    owner.cli_main(["presence"]); seen.append(capsys.readouterr())
    monkeypatch.setenv("NEXUS_OWNER_HUB_TOKEN", TOKEN + "-wrong")                 # 401 path
    owner.cli_main(["send", "m2"]); seen.append(capsys.readouterr())
    monkeypatch.setenv("NEXUS_OWNER_HUB_TOKEN", TOKEN)
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", _free_port_url())                   # connection error path
    owner.cli_main(["send", "m3"]); seen.append(capsys.readouterr())
    for c in seen:
        assert TOKEN not in c.out + c.err
    assert TOKEN not in caplog.text
    assert TOKEN not in json.dumps(SqliteStore().rows())


def test_wrong_token_leaves_message_queued(hub, monkeypatch, capsys):
    monkeypatch.setenv("NEXUS_OWNER_HUB_TOKEN", "wrong")
    assert owner.cli_main(["send", "m"]) == 0
    assert capsys.readouterr().out.startswith("queued")
    assert len(SqliteStore().rows(owner._out())) == 1


def test_token_file_must_be_private(hub, monkeypatch, tmp_path, capsys):
    monkeypatch.delenv("NEXUS_OWNER_HUB_TOKEN")
    assert owner.cli_main(["send", "m"]) == 2
    assert "no hub token" in capsys.readouterr().err
    f = tmp_path / ".config" / "nexus" / "owner-hub-token"
    f.parent.mkdir(parents=True)
    f.write_text(TOKEN + "\n")
    f.chmod(0o644)
    assert owner.cli_main(["send", "m"]) == 2
    err = capsys.readouterr().err
    assert "must not be readable" in err and TOKEN not in err
    f.chmod(0o600)
    assert owner.cli_main(["send", "m"]) == 0
    assert hub.auth[-1] == "Bearer " + TOKEN


@pytest.mark.parametrize("url", ["http://hub.example.org", "ftp://127.0.0.1", "http://127.0.0.1.evil.org"])
def test_only_https_or_loopback_http(hub, monkeypatch, capsys, url):
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", url)
    assert owner.cli_main(["send", "m"]) == 2
    assert "https" in capsys.readouterr().err
    assert SqliteStore().rows("owner/") == []


def test_no_built_in_url(monkeypatch):
    """The public client has no default hub: without $NEXUS_OWNER_HUB_URL and an overlay it refuses."""
    monkeypatch.delenv("NEXUS_OWNER_HUB_URL", raising=False)
    monkeypatch.setattr(owner, "_overlay", lambda: {})
    with pytest.raises(owner.OwnerError, match="NEXUS_OWNER_HUB_URL"):
        owner._base_url()


def test_overlay_supplies_url_and_legacy_token_file(monkeypatch, tmp_path):
    """Site defaults from the optional overlay: the hub URL and an extra token file; the public paths still win."""
    legacy = tmp_path / "legacy-token"
    legacy.write_text("legacy\n")
    legacy.chmod(0o600)
    monkeypatch.delenv("NEXUS_OWNER_HUB_URL", raising=False)
    monkeypatch.delenv("NEXUS_OWNER_HUB_TOKEN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(owner, "_overlay", lambda: {"url": "https://hub.example.org/", "token_files": [str(legacy)]})
    assert owner._base_url() == "https://hub.example.org"
    assert owner._token() == "legacy"
    shared = tmp_path / ".config" / "nexus" / "owner-hub-token"
    shared.parent.mkdir(parents=True)
    shared.write_text("shared")
    shared.chmod(0o600)
    assert owner._token() == "shared"


def test_phi_workspace_refuses(hub, monkeypatch, capsys):
    monkeypatch.setenv("NEXUS_SENSITIVITY", "phi")
    assert owner.cli_main(["send", "m"]) == 2
    assert "PHI" in capsys.readouterr().err and not hub.messages


def _send_as(sender, age_h=0.0):
    """One bus message from `sender`, stamped `age_h` hours ago (the id carries the time)."""
    import time
    from nexus_lite import filebus
    from nexus_lite._db import get_bus_dir
    bus = filebus.open_bus(get_bus_dir())
    _send_as.n += 1                            # new_id never goes back in time, so build an aged id by hand
    mid = "m%013d-%08x-%06d" % (int((time.time() - age_h * 3600) * 1000), 0xABCDEF, _send_as.n)
    bus.publish_message("lead", mid, sender=sender, kind="dm", summary="s", body="b")


_send_as.n = 0


def _labels(hub):
    return sorted(p["label"] for p in hub.presence["peers"])


def test_presence_includes_recent_non_pty_senders(hub):
    for n in ("edge-a", "edge-b", "edge-c"):
        _send_as(n)
    _send_as("edge-old", age_h=30)             # outside the 24 h window
    _send_as("owner")                          # the hub's own replies
    _send_as("concierge")
    assert owner.cli_main(["presence"]) == 0
    peers = hub.presence["peers"]
    assert _labels(hub) == ["edge-a", "edge-b", "edge-c", "lead"]
    assert [p["kind"] for p in peers if p["label"] == "lead"] == ["gateway"]
    assert {p["kind"] for p in peers if p["label"] != "lead"} == {"session"}


def test_presence_active_within_window_and_no_duplicates(hub):
    mtm.bus_register("edge-a")                 # live PTY-style member that also sent
    _send_as("edge-a")
    _send_as("edge-a")
    _send_as("lead")                           # the lead is the gateway entry, not a member
    _send_as("edge-old", age_h=30)
    owner.cli_main(["presence"])
    assert _labels(hub) == ["edge-a", "lead"]
    owner.cli_main(["presence", "--active-within", "48"])
    assert _labels(hub) == ["edge-a", "edge-old", "lead"]


def test_presence_members_add_and_only_restricts(hub, tmp_path):
    _send_as("edge-a")
    f = tmp_path / "members.txt"
    f.write_text("edge-c\n# comment\n\nedge-a\n", encoding="utf-8")
    owner.cli_main(["presence", "--members", "edge-b,edge-a", "--members-file", str(f)])
    assert _labels(hub) == ["edge-a", "edge-b", "edge-c", "lead"]
    owner.cli_main(["presence", "--members", "edge-b", "--only"])
    assert _labels(hub) == ["edge-b", "lead"]
    assert owner.cli_main(["presence", "--only"]) == 2
    assert owner.cli_main(["presence", "--members", "bad/name"]) == 2


# ------------------------------------------------------------------ pull --watch (long-poll)
def test_pull_passes_wait_only_when_positive_and_only_on_the_first_page(hub):
    hub.long_poll = True
    hub.replies = [{"seq": 1, "project": "proj", "to_agent": "builder", "kind": "dm", "body": "x", "msg_id": "r1"}]
    res = owner.pull(wait=7)
    assert res["delivered"] == 1 and res["waited"] is True
    assert hub.queries == ["wait=7", "cursor=1"]            # page 2 drains without waiting
    hub.queries.clear()
    assert owner.pull()["waited"] is False
    assert hub.queries == ["cursor=1"]                       # no wait param by default


def test_pull_wait_is_capped_at_the_hub_limit(hub):
    hub.long_poll = True
    owner.pull(wait=999)
    assert hub.queries == ["wait=%d" % owner.MAX_WAIT_S]


def test_watch_long_poll_hub_does_not_sleep_and_delivers(hub, capsys):
    hub.long_poll = True
    hub.replies = [{"seq": 1, "project": "proj", "to_agent": "builder", "kind": "dm", "body": "hi", "msg_id": "r1"}]
    naps = []
    owner.watch(wait=3, max_iter=2, sleep=naps.append)
    assert naps == []
    assert [m["content"] for m in _inbox("builder")] == ["hi"] and hub.ack == 1
    assert hub.queries[0] == "wait=3"
    assert "delivered 1" in capsys.readouterr().out


def test_watch_old_hub_without_wait_sleeps_a_fixed_interval(hub):
    hub.long_poll = False                                    # ignores `wait`, answers at once
    naps = []
    owner.watch(wait=25, max_iter=3, sleep=naps.append)
    assert naps == [owner.OLD_HUB_S] * 3 and len(hub.queries) == 3


def test_watch_backs_off_on_errors_doubling_to_the_cap_and_resets_on_success(hub, monkeypatch, capsys):
    hub.long_poll = True
    hub.fail_get = 3
    naps = []
    owner.watch(max_iter=4, sleep=naps.append)
    assert naps == [2.0, 4.0, 8.0]                           # 3 failures back off; the 4th call succeeds (no nap)
    hub.fail_get = 1
    naps.clear()
    owner.watch(max_iter=2, sleep=naps.append)
    assert naps == [2.0]                                     # reset after the success
    assert "retry in 2s" in capsys.readouterr().err
    monkeypatch.setattr(owner, "BACKOFF_MAX_S", 5.0)
    hub.fail_get = 4
    naps.clear()
    owner.watch(max_iter=4, sleep=naps.append)
    assert naps == [2.0, 4.0, 5.0, 5.0]


def test_watch_unreachable_hub_never_raises(hub, monkeypatch):
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", _free_port_url())
    naps = []
    owner.watch(max_iter=2, sleep=naps.append)
    assert naps == [2.0, 4.0]


def test_cli_pull_watch_exits_cleanly_on_ctrl_c(hub, monkeypatch):
    def boom(*a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(owner, "watch", boom)
    assert owner.cli_main(["pull", "--watch"]) == 0


def test_cli_pull_watch_passes_lead_and_wait(hub, monkeypatch):
    seen = []
    monkeypatch.setattr(owner, "watch", lambda lead, wait: seen.append((lead, wait)))
    assert owner.cli_main(["pull", "--watch", "--lead", "planner", "--wait", "9"]) == 0
    assert owner.cli_main(["pull", "--watch"]) == 0
    assert seen == [("planner", 9), (None, owner.MAX_WAIT_S)]


# ------------------------------------------------------------------ meeting rooms
def _meta(target, mid):
    return filebus.open_bus(get_bus_dir()).read_message(target, mid)["meta"]


def test_send_to_room_posts_to_room_with_idempotent_msg_id(hub, capsys):
    hub.rooms["rm-1"] = "open"
    assert owner.cli_main(["send", "--to", "room:rm-1", "my view", "--from", "builder"]) == 0
    (mid, body), = hub.messages.items()
    assert body["to_room"] == "rm-1" and body["kind"] == "dm" and body["body"] == "my view"
    assert body["msg_id"] == mid and body["from_iid"] == "builder" and body["project"] == "proj"
    assert "sent " + mid in capsys.readouterr().out
    assert SqliteStore().rows(owner._out()) == []


def test_send_to_room_python_api_retries_with_same_id(hub):
    hub.rooms["rm-1"] = "open"
    hub.fail_next = 1                                       # processed, then answered 500
    res = owner.send("x", to="room:rm-1")
    assert res["state"] == "queued"
    assert owner.pull()["sent"] == 1                        # retried: same msg_id, one post at the hub
    assert len(hub.messages) == 1 and hub.posts == 2


@pytest.mark.parametrize("setup,reason", [
    (lambda h: None, "unknown room"),
    (lambda h: h.rooms.update({"rm-1": "closed"}), "is closed"),
    (lambda h: (h.rooms.update({"rm-1": "open"}), setattr(h, "seated", False)), "no seat"),
])
def test_room_refusal_goes_dead_once_with_a_clear_message(hub, capsys, setup, reason):
    setup(hub)
    assert owner.cli_main(["send", "--to", "room:rm-1", "hello"]) == 2
    err = capsys.readouterr().err
    assert "dropped to owner/dead (room rm-1" in err and reason in err
    store = SqliteStore()
    assert store.rows(owner._out()) == [] and len(store.rows(owner._dead())) == 1
    hub.posts = 0
    owner.pull()
    assert hub.posts == 0                                   # never retried


def test_room_send_rejects_bad_input_before_queueing(hub, capsys):
    for args in (["--to", "rm-1"], ["--to", "room:"], ["--to", "room:a b"], ["--to", "room:rm-1", "--kind", "owner.report"]):
        assert owner.cli_main(["send", "x"] + args) == 2
    assert owner.cli_main(["send", "--to", "room:rm-1", "x" * 4001]) == 2
    assert "4000" in capsys.readouterr().err
    assert hub.posts == 0 and SqliteStore().rows(owner._out()) == []


def test_pull_room_reply_keeps_room_id_and_names_the_room(hub):
    hub.replies = [
        {"seq": 1, "project": "proj", "to_agent": "builder", "kind": "room", "room_id": "rm-1",
         "body": "agenda: limits", "msg_id": "r1"},
        {"seq": 2, "project": "proj", "to_agent": "gateway", "kind": "room", "room_id": "rm-1",
         "body": "my view", "from": "lambda/nexus/claude:ab12", "msg_id": "r2"},
    ]
    assert owner.pull()["delivered"] == 2
    (b,) = _inbox("builder")
    assert _meta("builder", b["id"])["room_id"] == "rm-1" and b["sender"] == "owner"
    assert b["content"].startswith("[room rm-1] owner: agenda: limits")
    assert 'nexus-lite owner send --to room:rm-1 "..."' in b["content"]
    (m,) = _inbox("lead")
    assert _meta("lead", m["id"])["room_id"] == "rm-1" and m["content"].startswith("[room rm-1] lambda/nexus/claude:ab12: my view")
    assert hub.ack == 2
    owner.pull()
    assert len(_inbox("builder")) == 1                      # deduped


def test_plain_reply_has_no_room_id(hub):
    hub.replies = [{"seq": 1, "project": "proj", "to_agent": "builder", "kind": "dm", "body": "hi", "msg_id": "r1"}]
    owner.pull()
    (b,) = _inbox("builder")
    assert "room_id" not in _meta("builder", b["id"]) and b["content"] == "hi"


# ------------------------------------------------------------------ state per hub URL
def test_ns_differs_per_url_and_is_stable(hub, monkeypatch):
    a = owner._ns()
    assert a == owner._ns() and len(a) == 10
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", hub.url + "/")     # trailing slash is the same hub
    assert owner._ns() == a
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", "https://other.example/hub")
    assert owner._ns() != a


def test_switching_url_keeps_queue_cursor_and_seen_apart(hub, monkeypatch):
    down = _free_port_url()
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", down)
    r = owner.send("queued for the dead hub")
    assert r["state"] == "queued"
    ns_down = owner._ns()
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", hub.url)
    hub.replies = [{"seq": 5, "project": "proj", "to_agent": "gateway", "kind": "dm", "body": "hi", "msg_id": "r5"}]
    assert owner.send("on the live hub")["pending"] == 0      # the other hub's queue is not touched
    assert len(hub.messages) == 1
    owner.pull()
    store = SqliteStore()
    assert store.get(owner._cursor()) == "5"
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", down)             # back: no cursor, its own queue
    assert store.get(owner._cursor()) is None
    assert len(store.rows("owner/%s/out/" % ns_down)) == 1


def test_queued_send_flushes_when_its_endpoint_is_active_again(hub, monkeypatch):
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", _free_port_url())
    owner.send("later")
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", hub.url)
    assert hub.messages == {}
    # same hub url as when queued: simulate by queueing under hub.url while it fails
    hub.fail_next = 1
    owner.send("retry me")
    assert len(SqliteStore().rows(owner._out())) == 1
    assert owner.pull()["sent"] == 1 and len(hub.messages) == 1


def test_legacy_keys_migrate_to_current_namespace(hub):
    store = SqliteStore()
    store.set("owner/out/ol-0000000000001-old", json.dumps({"project": "p", "from_iid": "", "kind": "dm",
                                                            "body": "old", "msg_id": "ol-0000000000001-old"}))
    store.set("owner/dead/x", "{}")
    store.set("owner/seen/m1", "3")
    store.set("owner/cursor", "3")
    assert owner.pull()["sent"] == 1                              # the old queued message is not lost
    store = SqliteStore()
    assert store.get(owner._cursor()) == "3" and store.get(owner._dead() + "x") == "{}"
    assert store.get(owner._seen() + "m1") == "3"
    assert store.rows("owner/out/") == [] and store.get("owner/cursor") is None
    assert "ol-0000000000001-old" in hub.messages


def test_per_url_token_file_wins_over_shared_file(hub, monkeypatch, tmp_path):
    monkeypatch.delenv("NEXUS_OWNER_HUB_TOKEN")
    d = tmp_path / ".config" / "nexus"
    d.mkdir(parents=True)
    for name, tok in (("owner-hub-token", "shared"), ("hub-token." + owner._ns(), TOKEN)):
        (d / name).write_text(tok)
        (d / name).chmod(0o600)
    assert owner._token() == TOKEN


@pytest.mark.parametrize("url,ok", [
    ("https://hub.example.org", True), ("http://127.0.0.1:8080", True), ("http://localhost:1/x", True),
    ("http://hub.team.svc:4080/hub", True), ("http://hub.team.svc.cluster.local:4080/hub/", True),
    ("http://evil.svc.example.com/hub", False), ("http://notsvc/hub", False), ("http://svc/hub", False),
    ("http://hub.example.org", False), ("ftp://hub.team.svc", False),
])
def test_url_rule_table(monkeypatch, url, ok):
    monkeypatch.setenv("NEXUS_OWNER_HUB_URL", url)
    if ok:
        assert owner._base_url() == url.rstrip("/")
    else:
        with pytest.raises(owner.OwnerError):
            owner._base_url()
