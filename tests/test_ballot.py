"""nexus-lite ballot: agreement among agents done by code (open, cast, status; result announced by code)."""

import hashlib
import json

import pytest

from nexus_lite import _db
from nexus_lite import ballot as B
from nexus_lite.memory import mtm

TEAM = ["lead", "analyst", "writer", "stats"]


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    monkeypatch.setenv("NEXUS_LITE_DIR", str(w))
    monkeypatch.setenv("NEXUS_LITE_HOME", str(w))
    monkeypatch.setenv("NEXUS_LITE_SOCK_DIR", str(tmp_path / "s"))
    monkeypatch.chdir(tmp_path)
    _db.reset_init()
    return w


def inbox(name):
    return [m for m in mtm.bus_read(target=name, since_seq=0, limit=1000) if m["target"] == name]


def results(name):
    return [json.loads(m["content"]) for m in inbox(name) if m["kind"] == "ballot-result"]


# --- open ---------------------------------------------------------------------------------

def test_open_notifies_every_voter_and_hashes_attachments(tmp_path):
    (tmp_path / "report.md").write_text("final report\n")
    B.open_ballot("b1", "adopt report.md?", TEAM, opener="lead", attach=["report.md"])
    for v in TEAM:
        assert [m["kind"] for m in inbox(v)] == ["ballot"]
        assert "nexus-lite ballot cast b1 yes" in inbox(v)[0]["content"]
    st = B.status("b1")
    assert st["question"] == "adopt report.md?" and st["voters"] == TEAM and st["decided"] is None
    assert st["attach"] == [{"path": "report.md", "sha256": hashlib.sha256(b"final report\n").hexdigest()}]


def test_open_refuses_a_duplicate_id_unknown_rule_or_bad_tie_break():
    B.open_ballot("b1", "q", TEAM, opener="lead")
    with pytest.raises(ValueError):
        B.open_ballot("b1", "q again", TEAM, opener="lead")
    with pytest.raises(ValueError):
        B.open_ballot("b2", "q", TEAM, opener="lead", rule="unanimous")
    with pytest.raises(ValueError):
        B.open_ballot("b3", "q", TEAM, opener="lead", tie_break="nobody")


def test_open_refuses_a_missing_attachment():
    with pytest.raises(FileNotFoundError):
        B.open_ballot("b1", "q", TEAM, opener="lead", attach=["missing.md"])


# --- cast and the majority rule -----------------------------------------------------------

def test_majority_yes_decides_and_announces_once():
    B.open_ballot("b1", "q", TEAM, opener="lead", notify=["harness"])
    B.cast("b1", "lead", "yes")
    B.cast("b1", "analyst", "yes")
    assert B.status("b1")["decided"] is None
    st = B.cast("b1", "writer", "yes")
    assert st["decided"] == "yes" and st["yes"] == 3 and st["missing"] == ["stats"]
    for target in ("lead", "harness"):
        assert [r["decided"] for r in results(target)] == ["yes"]
    with pytest.raises(ValueError):            # decided: no more votes
        B.cast("b1", "stats", "no")
    assert len(results("harness")) == 1


def test_no_decides_as_soon_as_yes_cannot_reach_a_majority():
    B.open_ballot("b1", "q", TEAM, opener="lead")
    B.cast("b1", "analyst", "no")
    st = B.cast("b1", "writer", "no")          # 4 voters: yes can reach at most 2, not > 2
    assert st["decided"] == "no"


def test_tie_break_waits_for_everyone_then_follows_the_tie_breaker():
    B.open_ballot("b1", "q", TEAM, opener="lead", tie_break="lead")
    B.cast("b1", "analyst", "no")
    B.cast("b1", "writer", "no")
    assert B.status("b1")["decided"] is None   # a 2-2 tie is still possible
    B.cast("b1", "stats", "yes")
    st = B.cast("b1", "lead", "yes")
    assert st["decided"] == "yes" and st["tie_broken_by"] == "lead"


def test_a_later_vote_replaces_an_earlier_one():
    B.open_ballot("b1", "q", TEAM, opener="lead")
    B.cast("b1", "analyst", "no")
    B.cast("b1", "analyst", "yes")
    assert B.status("b1")["votes"] == {"analyst": "yes"}


@pytest.mark.parametrize("bad", [("nobody", "yes"), ("analyst", "maybe")])
def test_cast_refuses_a_non_voter_or_a_choice_other_than_yes_no(bad):
    B.open_ballot("b1", "q", TEAM, opener="lead")
    with pytest.raises(ValueError):
        B.cast("b1", *bad)


def test_cast_refuses_an_unknown_ballot():
    with pytest.raises(KeyError):
        B.cast("nope", "lead", "yes")


def test_a_quoted_or_capitalised_choice_is_read_as_yes_no():
    B.open_ballot("b1", "q", TEAM, opener="lead")
    B.cast("b1", "analyst", '"Yes"')
    assert B.status("b1")["votes"] == {"analyst": "yes"}


# --- the record is the bus; status is recomputed and validated --------------------------

def test_status_ignores_hand_written_records_from_non_voters_or_with_bad_choices():
    B.open_ballot("b1", "q", TEAM, opener="lead")
    mtm.bus_send("ballot:b1", json.dumps({"vote": "yes"}), sender="intruder", kind="ballot-cast")
    mtm.bus_send("ballot:b1", json.dumps({"vote": "maybe"}), sender="analyst", kind="ballot-cast")
    mtm.bus_send("ballot:b1", "not json", sender="writer", kind="ballot-cast")
    assert B.status("b1")["votes"] == {}


def test_status_of_an_unknown_ballot_is_a_key_error():
    with pytest.raises(KeyError):
        B.status("nope")


# --- CLI: what a member runs (voter = NEXUS_AGENT) ------------------------------------------

def _cli(ws, tmp_path, agent, *args):
    import subprocess
    import sys
    from pathlib import Path
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "home"), "NEXUS_LITE_DIR": str(ws),
           "NEXUS_LITE_SOCK_DIR": str(tmp_path / "s"), "NEXUS_AGENT": agent,
           "PYTHONPATH": str(Path(__file__).resolve().parent.parent)}
    return subprocess.run([sys.executable, "-m", "nexus_lite", "ballot", *args], env=env, cwd=tmp_path,
                          capture_output=True, text=True, timeout=60)


def test_cli_open_cast_status_and_result(ws, tmp_path):
    (tmp_path / "r.md").write_text("r\n")
    p = _cli(ws, tmp_path, "lead", "open", "b1", "--question", "adopt r.md?", "--voters", "lead,analyst,writer",
             "--attach", "r.md", "--notify", "harness")
    assert p.returncode == 0, p.stderr
    assert _cli(ws, tmp_path, "analyst", "cast", "b1", "yes").returncode == 0
    p = _cli(ws, tmp_path, "writer", "status", "b1")
    assert p.returncode == 0 and "undecided" in p.stdout and "yes=1" in p.stdout
    p = _cli(ws, tmp_path, "writer", "cast", "b1", "yes")
    assert p.returncode == 0 and "decided: yes" in p.stdout
    _db.reset_init()
    assert [r["decided"] for r in results("harness")] == ["yes"]
    p = _cli(ws, tmp_path, "lead", "status", "b1", "--json")
    assert json.loads(p.stdout)["decided"] == "yes"


def test_cli_refusals_exit_2_with_a_reason(ws, tmp_path):
    _cli(ws, tmp_path, "lead", "open", "b1", "--question", "q", "--voters", "lead,analyst")
    p = _cli(ws, tmp_path, "intruder", "cast", "b1", "yes")
    assert p.returncode == 2 and "not a voter" in p.stderr
    p = _cli(ws, tmp_path, "analyst", "cast", "nope", "yes")
    assert p.returncode == 2 and "no ballot" in p.stderr


def test_cli_a_member_cannot_vote_or_open_under_another_name(ws, tmp_path):
    """Inside a member NEXUS_AGENT is its identity: --as may only repeat it (run 11: nothing stopped one member from
    casting as another, and the count cannot tell)."""
    _cli(ws, tmp_path, "lead", "open", "b1", "--question", "q", "--voters", "lead,analyst,writer")
    p = _cli(ws, tmp_path, "analyst", "cast", "b1", "yes", "--as", "writer")
    assert p.returncode == 2 and "NEXUS_AGENT" in p.stderr
    assert _cli(ws, tmp_path, "analyst", "status", "b1", "--json").stdout.count('"writer": "yes"') == 0
    p = _cli(ws, tmp_path, "analyst", "open", "b2", "--question", "q", "--voters", "lead,analyst", "--as", "lead")
    assert p.returncode == 2 and "NEXUS_AGENT" in p.stderr
    assert _cli(ws, tmp_path, "analyst", "cast", "b1", "yes", "--as", "analyst").returncode == 0   # same name: fine


def test_cli_as_still_names_the_voter_outside_a_member(ws, tmp_path):
    _cli(ws, tmp_path, "lead", "open", "b1", "--question", "q", "--voters", "lead,analyst")
    p = _cli(ws, tmp_path, "", "cast", "b1", "yes", "--as", "analyst")     # a person or script, no NEXUS_AGENT
    assert p.returncode == 0, p.stderr


# --- team channel (PI 2026-11-17: ballots in the common chat, not by direct messages) ---------

def test_with_the_team_channel_a_ballot_is_announced_and_decided_once_on_all(monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_BALLOT_CHANNEL", "ALL")
    B.open_ballot("b9", "end the epoch?", TEAM, opener="lead", notify=["harness"])
    for v in TEAM:
        assert not [m for m in inbox(v) if m["kind"] == "ballot"]           # no direct message per voter
    shared = [m for m in mtm.bus_read(target="ALL", since_seq=0, limit=1000) if m["target"] == "ALL"]
    assert [m["kind"] for m in shared] == ["ballot"] and "voters: lead, analyst, writer, stats" in shared[0]["content"]
    for v in TEAM[:3]:
        B.cast("b9", v, "yes")
    shared = [m for m in mtm.bus_read(target="ALL", since_seq=0, limit=1000) if m["target"] == "ALL"]
    assert [m["kind"] for m in shared] == ["ballot", "ballot-result"]
    assert results("harness")[0]["decided"] == "yes" and results("lead") == []


def test_an_unknown_team_channel_is_refused(monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_BALLOT_CHANNEL", "lead")
    with pytest.raises(ValueError):
        B.open_ballot("b10", "q?", TEAM, opener="lead")
    monkeypatch.delenv("NEXUS_LITE_BALLOT_CHANNEL")
    assert B.open_ballot("b10", "q?", TEAM, opener="lead")["decided"] is None   # nothing was recorded before


def test_an_all_message_is_unhandled_for_everyone_but_its_sender():
    mtm.bus_send("ALL", "plan v1", sender="lead")
    assert mtm.bus_read(target="lead", unacked=True) == []
    assert [m["sender"] for m in mtm.bus_read(target="analyst", unacked=True)] == ["lead"]
    assert len(mtm.bus_read(target="lead", since_seq=0)) == 1          # still in the sender's history


# --- live voters (PI 2026-11-17: ballots named members who were no longer running) ---------

def test_with_live_voters_a_ballot_naming_a_member_without_a_session_is_refused(monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_BALLOT_LIVE_VOTERS", "1")
    monkeypatch.setattr(mtm, "bus_live_names", lambda: {"lead"})
    with pytest.raises(ValueError, match="analyst"):
        B.open_ballot("b11", "end?", ["lead", "analyst"], opener="lead")
    assert B.open_ballot("b11", "end?", ["lead"], opener="lead")["voters"] == ["lead"]   # nothing recorded before


def test_without_the_switch_any_voter_is_accepted(monkeypatch):
    monkeypatch.setattr(mtm, "bus_live_names", lambda: set())
    assert B.open_ballot("b12", "end?", TEAM, opener="lead")["voters"] == TEAM


# --- per-call channel ----------------------------------------------------------

def _on(name):
    return [m for m in mtm.bus_read(target=name, since_seq=0, limit=1000) if m["target"] == name]


def test_a_per_call_channel_gets_the_question_and_the_result_and_no_direct_messages(monkeypatch):
    monkeypatch.delenv("NEXUS_LITE_BALLOT_CHANNEL", raising=False)
    B.open_ballot("c1", "end the epoch?", TEAM, opener="lead", notify=["harness"], channel="room-x")
    for v in TEAM:
        assert not [m for m in inbox(v) if m["kind"] == "ballot"]
    assert [m["kind"] for m in _on("room-x")] == ["ballot"] and "room-x" in _on("room-x")[0]["content"]
    assert B.status("c1")["channel"] == "room-x"
    for v in TEAM[:3]:
        B.cast("c1", v, "yes")
    assert [m["kind"] for m in _on("room-x")] == ["ballot", "ballot-result"]
    assert not _on("ALL")
    assert results("harness")[0]["decided"] == "yes" and results("lead") == []


def test_a_per_call_channel_overrides_the_env_default(monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_BALLOT_CHANNEL", "ALL")
    B.open_ballot("c2", "q?", TEAM, opener="lead", channel="room-x")
    for v in TEAM[:3]:
        B.cast("c2", v, "yes")
    assert [m["kind"] for m in _on("room-x")] == ["ballot", "ballot-result"] and not _on("ALL")


def test_without_a_channel_env_all_and_unset_are_unchanged(monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_BALLOT_CHANNEL", "ALL")
    B.open_ballot("c3", "q?", TEAM, opener="lead")
    assert [m["kind"] for m in _on("ALL")] == ["ballot"] and B.status("c3")["channel"] == "ALL"
    monkeypatch.delenv("NEXUS_LITE_BALLOT_CHANNEL")
    B.open_ballot("c4", "q?", TEAM, opener="lead")
    assert [m["kind"] for m in inbox("lead")] == ["ballot"] and B.status("c4")["channel"] is None


def test_an_invalid_channel_is_refused_before_anything_is_recorded():
    for bad in ("a/b", "", "a\nb", ".."):
        with pytest.raises(ValueError):
            B.open_ballot("c5", "q?", TEAM, opener="lead", channel=bad)
    with pytest.raises(KeyError):
        B.status("c5")
    assert B.open_ballot("c5", "q?", TEAM, opener="lead", channel="room-x")["decided"] is None


def test_a_ballot_opened_before_per_call_channels_falls_back_to_the_env(monkeypatch):
    import json as _j
    mtm.bus_send("ballot:old", _j.dumps({"question": "q", "voters": TEAM, "rule": "majority", "tie_break": None,
                                         "attach": [], "notify": []}), sender="lead", kind="ballot-open")
    monkeypatch.setenv("NEXUS_LITE_BALLOT_CHANNEL", "ALL")
    for v in TEAM[:3]:
        B.cast("old", v, "yes")
    assert [m["kind"] for m in _on("ALL")] == ["ballot-result"]


def test_cli_channel_flag(ws, tmp_path):
    p = _cli(ws, tmp_path, "lead", "open", "c6", "--question", "q", "--voters", "lead,analyst", "--channel", "room-x")
    assert p.returncode == 0, p.stderr
    assert [m["kind"] for m in _on("room-x")] == ["ballot"] and not inbox("analyst")
