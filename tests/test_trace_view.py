import json
import re

from nexus_lite import trace_view as tv
from nexus_lite.cli import main

V = 1
MOCK = [
    {"t": "run_start", "run_id": "r1", "agent": "a"},
    {"t": "turn_start", "turn": 1},
    {"t": "tool_call", "name": "run_command", "kind": "exec", "argv": ["curl", "--token", "abc", "API_KEY=zzz", "Bearer qq"]},
    {"t": "stop", "turn": 1, "reason": "tool_use", "total_tokens": 10, "cumulative": {"total_tokens": 10}},
    {"t": "turn_start", "turn": 2},
    {"t": "stop", "turn": 2, "reason": "end_turn", "total_tokens": 7, "cumulative": {"total_tokens": 17}},
    {"t": "done", "status": "success", "exit_code": 0, "run_id": "r1"},
]
REFUSAL = [
    {"t": "run_start", "run_id": "r2"},
    {"t": "turn_start", "turn": 1},
    {"t": "policy_violation_recovered", "kind": "allowlist", "tool": "run_command"},
    {"t": "stop", "turn": 1, "reason": "tool_use", "total_tokens": 5, "cumulative": {"total_tokens": 5}},
    {"t": "compaction", "reason": "threshold", "tokens_before": 900, "tokens_after": 300, "folded": 4},
    {"t": "turn_start", "turn": 2},
    {"t": "future_event", "x": "<script>"},
    {"t": "stop", "turn": 2, "reason": "<b>end_turn</b>", "total_tokens": 3, "cumulative": {"total_tokens": 8}},
    {"t": "done", "status": "success", "exit_code": 0},
]


def write(p, events, junk=False):
    with open(p, "w") as f:
        for e in events:
            f.write(json.dumps({**e, "schema_version": V}) + "\n")
        if junk:
            f.write("not json\n[1]\n")


def test_mock_trace_turns_tokens_and_redacted_argv(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, MOCK, junk=True)
    s = tv.summarize(tv.read_events(str(p)))
    assert [t["tokens"] for t in s["turns"]] == [10, 7]
    assert [t["cumulative"] for t in s["turns"]] == [10, 17]
    assert s["totals"]["tool_calls"] == 1 and s["totals"]["tokens"] == 17
    out = tv.render_text(s)
    assert "***" in out and "abc" not in out and "zzz" not in out and "qq" not in out


def test_policy_refusal_and_compaction_appear(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, REFUSAL)
    s = tv.summarize(tv.read_events(str(p)))
    assert s["totals"]["policy_violations"] == 1 and s["totals"]["compactions"] == 1
    out = tv.render_text(s)
    assert "policy_violation_recovered allowlist" in out and "compaction threshold 900->300" in out
    assert "stop=tool_use" in out and "stop=end_turn" in out.replace("<b>", "").replace("</b>", "")


def test_unknown_event_skipped(tmp_path):
    p = tmp_path / "t.jsonl"
    write(p, REFUSAL)
    s = tv.summarize(tv.read_events(str(p)))
    assert len(s["turns"]) == 2 and "future_event" not in tv.render_text(s)


def test_html_escaped_and_no_external_requests(tmp_path):
    p, out = tmp_path / "t.jsonl", tmp_path / "o.html"
    write(p, REFUSAL)
    assert main(["trace", "view", str(p), "--html", str(out)]) == 0
    h = out.read_text()
    assert "<script" not in h and "&lt;b&gt;end_turn" in h
    assert not re.search(r"https?://|src=|<link|@import|url\(", h)
    assert "policy_violation_recovered" in h and "compaction" in h


def test_cli_summary_and_missing_file(tmp_path, capsys):
    p = tmp_path / "t.jsonl"
    write(p, MOCK)
    assert main(["trace", "summary", str(p)]) == 0
    out = capsys.readouterr().out
    assert "turns=2" in out and "tokens=17" in out
    assert main(["trace", "view", str(tmp_path / "nope")]) == 1
