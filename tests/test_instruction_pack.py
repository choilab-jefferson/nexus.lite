import json
import os
import shutil
import subprocess

import pytest

from nexus_lite import cli
from nexus_lite.instructions import build_instruction_pack
from nexus_lite.loom import LoomAdapter, LoomResult, LoomStateLoop


@pytest.fixture
def tree(tmp_path):
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    (root / "sub").mkdir()
    (root / "docs").mkdir()
    (root / "CLAUDE.md").write_text("root rules\n@docs/a.md\n@docs/b.md\n")
    (root / "docs" / "a.md").write_text("A text\n@b.md\n")  # b imported twice
    (root / "docs" / "b.md").write_text("B text\n")
    (root / "sub" / "AGENTS.md").write_text("sub agents\n")
    return root


def _paths(pack):
    return [os.path.basename(s["path"]) for s in pack.manifest["sources"]]


def test_claude_md_with_two_imports_each_once(tree):
    pack = build_instruction_pack(tree / "sub", global_file=None)
    assert _paths(pack) == ["CLAUDE.md", "a.md", "b.md", "AGENTS.md"]
    for t in ("root rules", "A text", "B text", "sub agents"):
        assert pack.text.count(t) == 1
    assert all(s["bytes"] > 0 for s in pack.manifest["sources"])
    assert pack.includes_agents_md


def test_global_file_first(tree, tmp_path):
    g = tmp_path / "g" / "CLAUDE.md"
    g.parent.mkdir()
    g.write_text("global rules\n")
    pack = build_instruction_pack(tree, global_file=g)
    assert pack.manifest["sources"][0]["path"] == str(g.resolve())


def test_size_cap(tree):
    pack = build_instruction_pack(tree, global_file=None, max_bytes=30)
    assert pack.manifest["total_bytes"] <= 30
    assert any(s["reason"] == "size cap" for s in pack.manifest["skipped"])


def test_depth_cap(tree):
    pack = build_instruction_pack(tree, global_file=None, max_depth=0)
    assert _paths(pack) == ["CLAUDE.md"]
    assert any(s["reason"] == "depth cap" for s in pack.manifest["skipped"])


def test_import_outside_roots_refused(tree, tmp_path):
    secret = tmp_path / "secret.md"
    secret.write_text("TOPSECRET\n")
    (tree / "CLAUDE.md").write_text(f"x\n@{secret}\n@../secret.md\n")
    pack = build_instruction_pack(tree, global_file=None)
    assert "TOPSECRET" not in pack.text
    assert [s["reason"] for s in pack.manifest["skipped"]].count("outside allowed roots") >= 1
    ok = build_instruction_pack(tree, global_file=None, allow_roots=[tmp_path])
    assert "TOPSECRET" in ok.text


def test_symlink_escape_refused(tree, tmp_path):
    (tmp_path / "out.md").write_text("LEAK\n")
    os.symlink(tmp_path / "out.md", tree / "docs" / "link.md")
    (tree / "CLAUDE.md").write_text("@docs/link.md\n")
    assert "LEAK" not in build_instruction_pack(tree, global_file=None).text


def test_fenced_imports_ignored(tree):
    (tree / "CLAUDE.md").write_text("```\n@docs/a.md\n```\n")
    assert _paths(build_instruction_pack(tree, global_file=None)) == ["CLAUDE.md"]


def test_cli_pack_instructions(tree, tmp_path, capsys):
    out, man = tmp_path / "p.txt", tmp_path / "m.json"
    rc = cli.main(["pack", "instructions", "--start", str(tree), "--global-file", "",
                   "--out", str(out), "--manifest", str(man)])
    assert rc == 0
    assert "B text" in out.read_text()
    assert len(json.loads(man.read_text())["sources"]) == 3


class _Spy(LoomAdapter):
    def __init__(self):
        super().__init__(bin="/nonexistent")
        self.calls = []

    def _exec(self, args, trace_path, workspace=None, provider=None, model=None):
        text = None
        if "--context-pack" in args:
            with open(args[args.index("--context-pack") + 1], encoding="utf-8") as f:
                text = f.read()
        self.calls.append((args, text))
        return LoomResult(0, "ok", ok=True)


def test_adapter_opt_in_pack_and_no_agents_md(tree):
    pack = build_instruction_pack(tree / "sub", global_file=None)
    a = _Spy()
    a.run_prompt("hi")
    assert "--context-pack" not in a.calls[0][0]  # opt-in only
    a.run_prompt("hi", instruction_pack=pack)
    args, text = a.calls[1]
    assert "--no-agents-md" in args and "sub agents" in text
    only_claude = build_instruction_pack(tree, global_file=None, max_depth=0)
    (tree / "AGENTS.md").unlink(missing_ok=True)
    a.run_prompt("hi", instruction_pack=only_claude)
    assert "--no-agents-md" not in a.calls[2][0]


def test_state_loop_carries_pack(tree, tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DB", str(tmp_path / "l.db"))
    pack = build_instruction_pack(tree / "sub", global_file=None)
    seen = {}

    class A:
        def run_prompt(self, goal, extra_args=None, **kw):
            seen["args"] = extra_args
            with open(extra_args[extra_args.index("--context-pack") + 1], encoding="utf-8") as f:
                seen["text"] = f.read()
            return LoomResult(0, "ok", ok=True)

    LoomStateLoop(A(), run_id="r", instruction_pack=pack, checkpoint=False).run("g", lambda r: True)
    assert "--no-agents-md" in seen["args"] and "B text" in seen["text"]


@pytest.mark.skipif(not shutil.which("loom"), reason="loom not installed")
def test_real_loom_accepts_flags(tree, tmp_path):
    h = subprocess.run(["loom", "--help"], capture_output=True, text=True)
    if "--no-agents-md" not in (h.stdout + h.stderr):
        pytest.skip("installed loom lacks --no-agents-md")
    assert "--context-pack" in (h.stdout + h.stderr)
