import json
import os
import stat
import subprocess
import sys

import pytest

from nexus_lite import sessions
from nexus_lite.cli import main

# Fake loom: each call reads --context-in (a JSON list of prompts), appends its prompt, writes --context-out.
FAKE = r'''#!{py}
import json, os, sys
a = sys.argv[1:]
if a[:1] == ["capabilities"]:
    print(json.dumps({{"exit_codes": {{"ok": 0, "task_failure": 1}}}})); sys.exit(0)
g = lambda f: a[a.index(f) + 1] if f in a else None
hist = json.load(open(g("--context-in"))) if g("--context-in") else []
hist.append(a[a.index("-p") + 1])
if os.environ.get("LOOM_FAKE_FAIL"):
    open(g("--context-out"), "w").write("[]")
    sys.exit(1)
json.dump(hist, open(g("--context-out"), "w"))
if g("--trace"):
    open(g("--trace"), "w").write("{{}}\n")
print(json.dumps({{"seen": hist, "usage": {{"turns": len(hist)}}}}))
'''


@pytest.fixture
def ws(tmp_path, monkeypatch):
    p = tmp_path / "loom"
    p.write_text(FAKE.format(py=sys.executable))
    p.chmod(p.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("LOOM_BIN", str(p))
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "ws"))
    return tmp_path / "ws"


def ctx(name):
    return json.loads((sessions.sessions_dir() / name / "context.json").read_text())


def test_two_turns_share_context(ws):
    sessions.new("a")
    r1 = sessions.continue_("a", "one")
    r2 = sessions.continue_("a", "two")
    assert r1["_result"].result["seen"] == ["one"]
    assert r2["_result"].result["seen"] == ["one", "two"]
    rec = sessions.load("a")
    assert rec["turns"] == 2 and rec["status"] == "ok" and rec["usage"] == {"turns": 2}
    assert rec["trace"].endswith("trace-2.jsonl") and os.path.exists(rec["trace"])


def test_failed_turn_does_not_promote_context(ws, monkeypatch):
    sessions.new("a")
    sessions.continue_("a", "one")
    monkeypatch.setenv("LOOM_FAKE_FAIL", "1")
    sessions.continue_("a", "bad")
    assert ctx("a") == ["one"] and sessions.load("a")["status"] == "task_failure"


def test_fork_diverges_without_touching_parent(ws):
    sessions.new("p")
    sessions.continue_("p", "base")
    child = sessions.fork("p", "c")
    assert child["parent"] == "p"
    sessions.continue_("c", "child-only")
    sessions.continue_("p", "parent-only")
    assert ctx("c") == ["base", "child-only"]
    assert ctx("p") == ["base", "parent-only"]


def test_list_survives_process_restart_and_latest(ws, tmp_path):
    sessions.new("x")
    sessions.new("y")
    sessions.continue_("x", "hi")  # x is now most recently updated
    env = dict(os.environ, NEXUS_LITE_DIR=str(ws), PYTHONPATH=os.pathsep.join(sys.path))
    out = subprocess.run([sys.executable, "-m", "nexus_lite", "session", "list"], env=env,
                         capture_output=True, text=True, check=True).stdout
    assert [ln.split("\t")[0] for ln in out.splitlines()] == ["x", "y"]
    r = subprocess.run([sys.executable, "-m", "nexus_lite", "session", "continue", "--latest", "-p", "again"],
                       env=env, capture_output=True, text=True)
    assert r.returncode == 0 and json.loads(r.stdout)["seen"] == ["hi", "again"]


def test_cli_verbs_and_errors(ws, capsys):
    assert main(["session", "new", "s"]) == 0
    assert main(["session", "new", "s"]) == 1  # exists
    assert main(["session", "show", "nope"]) == 1
    assert main(["session", "new", "../bad"]) == 1
    assert main(["session", "continue", "-p", "x"]) == 2  # neither NAME nor --latest
    capsys.readouterr()
    assert main(["session", "continue", "s", "-p", "go"]) == 0
    assert json.loads(capsys.readouterr().out)["seen"] == ["go"]
    assert main(["session", "fork", "s", "t"]) == 0
    capsys.readouterr()
    assert main(["session", "show", "t"]) == 0
    assert json.loads(capsys.readouterr().out)["parent"] == "s"


def test_unavailable_loom_recorded(ws, monkeypatch):
    monkeypatch.setenv("LOOM_BIN", "/nonexistent/loom")
    sessions.new("u")
    rec = sessions.continue_("u", "x")
    assert rec["status"] == "unavailable" and not (sessions.sessions_dir() / "u" / "context.json").exists()
