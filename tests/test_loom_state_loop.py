import json
import os
import sys

import pytest

from nexus_lite import _db
from nexus_lite.loom import LoomAdapter, LoomResult, LoomStateLoop, find_loom


class FakeAdapter:
    def __init__(self, ok_at):
        self.ok_at, self.calls, self.args, self.prompts = ok_at, 0, [], []

    def run_prompt(self, goal, extra_args=None, **kw):
        self.calls += 1
        a = extra_args
        self.prompts.append(goal)
        self.args.append(list(a))
        if self.calls not in getattr(self, "skip_out", ()):
            with open(a[a.index("--context-out") + 1], "w") as f:
                json.dump({"schema_version": "loom.context.v1", "user_turn": self.calls, "messages": []}, f)
        ok = self.calls >= self.ok_at
        return LoomResult(0 if ok else 1, "ok" if ok else "task_failure", ok=ok, retryable=not ok, stdout=f"out{self.calls}")


def _arg(a, flag):
    return a[a.index(flag) + 1] if flag in a else None


def test_loop_chains_loom_context_out_into_context_in():
    ad = FakeAdapter(ok_at=3)
    loop = LoomStateLoop(ad, run_id="r", system="SYS", pack="PACK", checkpoint=False)
    recs = loop.run("g", verify=lambda r: True)
    assert [r.verified for r in recs] == [False, False, True]
    assert _arg(ad.args[0], "--context-in") is None  # first step: fresh conversation
    assert _arg(ad.args[1], "--context-in") == _arg(ad.args[0], "--context-out")
    assert _arg(ad.args[2], "--context-in") == _arg(ad.args[1], "--context-out")
    assert ad.prompts[0] == "g" and "step 1" in ad.prompts[1]


def test_frozen_pack_is_text_via_context_pack_not_context_in():
    ad = FakeAdapter(ok_at=1)
    packs = []
    orig = ad.run_prompt

    def spy(goal, extra_args=None, **kw):
        with open(_arg(extra_args, "--context-pack")) as f:
            packs.append(f.read())
        return orig(goal, extra_args=extra_args, **kw)
    ad.run_prompt = spy
    LoomStateLoop(ad, run_id="r", system="SYS", pack="PACK", checkpoint=False).run("g", verify=lambda r: True)
    assert "SYS" in packs[0] and "PACK" in packs[0]


def test_max_steps_enforced(monkeypatch):
    monkeypatch.setenv("NEXUS_MAX_STEPS", "2")
    ad = FakeAdapter(ok_at=99)
    assert len(LoomStateLoop(ad, run_id="r", checkpoint=False).run("g", verify=lambda r: True)) == 2


def test_checkpoint_to_db(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(_db, "get_db_path", lambda: tmp_path / "lite.db")
    LoomStateLoop(FakeAdapter(1), run_id="rid").run("g", verify=lambda r: True)
    with _db.connect() as con:
        rows = con.execute("SELECT run_id, step, verified FROM loom_state_steps").fetchall()
    assert [tuple(r) for r in rows] == [("rid", 1, 1)]


def test_missing_context_out_keeps_last_good_context():
    ad = FakeAdapter(ok_at=3)
    ad.skip_out = {2}
    LoomStateLoop(ad, run_id="r", checkpoint=False).run("g", verify=lambda r: True)
    assert _arg(ad.args[2], "--context-in") == _arg(ad.args[0], "--context-out")


def test_real_loom_two_steps_exit_zero(tmp_path):
    if not find_loom():
        pytest.skip("no loom binary")
    codes = []
    ad = LoomAdapter()
    orig = ad.run_prompt

    def spy(*a, **k):
        r = orig(*a, **k)
        codes.append(r.returncode)
        return r
    ad.run_prompt = spy
    recs = LoomStateLoop(ad, run_id="real", system="SYS", pack="PACK", max_steps=2, checkpoint=False).run(
        "say hi", verify=lambda r: False, provider="mock", workspace=str(tmp_path))
    assert codes == [0, 0] and len(recs) == 2


def test_custom_next_prompt_used_and_default_kept():
    ad = FakeAdapter(ok_at=3)
    LoomStateLoop(ad, run_id="r", checkpoint=False,
                  next_prompt=lambda g, vo, res: f"RETRY<{g}|{vo}|{res.status}>").run("g", verify=lambda r: True)
    assert ad.prompts[0] == "g" and ad.prompts[1].startswith("RETRY<g|previous step 1 not verified")
    assert "stop_class" not in ad.prompts[1]  # stop_class is None: no text for it in the default prompt
    seen = []
    LoomStateLoop(FakeAdapter(ok_at=2), run_id="r", checkpoint=False,
                  next_prompt=lambda g, vo, res: seen.append(res) or "p").run("g", verify=lambda r: True)
    assert len(seen) == 1 and seen[0].status == "task_failure" and seen[0].stdout == "out1"
    class SC(FakeAdapter):
        def run_prompt(self, goal, extra_args=None, **kw):
            r = super().run_prompt(goal, extra_args, **kw)
            r.stop_class = "task" if not r.ok else None
            return r
    ad = SC(ok_at=2)
    LoomStateLoop(ad, run_id="r", checkpoint=False).run("g", verify=lambda r: True)
    assert "stop_class=task" in ad.prompts[1]
    ad = FakeAdapter(ok_at=2)
    LoomStateLoop(ad, run_id="r", checkpoint=False).run("g", verify=lambda r: True)
    assert ad.prompts[1].startswith("g\n\nprevious step 1 not verified")


def test_retry_follows_loom_retryable_flag_not_status():
    class A(FakeAdapter):
        def __init__(self, retryable):
            super().__init__(ok_at=99)
            self.r = retryable

        def run_prompt(self, goal, extra_args=None, **kw):
            super().run_prompt(goal, extra_args, **kw)
            return LoomResult(1, "task_failure", retryable=self.r)
    for flag, steps in ((True, 3), (False, 1)):
        recs = LoomStateLoop(A(flag), run_id="r", max_steps=3, checkpoint=False).run("g", verify=lambda r: True)
        assert len(recs) == steps
    class B(A):
        def run_prompt(self, goal, extra_args=None, **kw):
            FakeAdapter.run_prompt(self, goal, extra_args, **kw)
            return LoomResult(4, "budget", retryable=True)  # any status: loom's flag wins
    assert len(LoomStateLoop(B(True), run_id="r", max_steps=3, checkpoint=False).run("g", verify=lambda r: True)) == 3


_INTEG = """#!{py}
import json, os, sys
if sys.argv[1:2] == ["capabilities"]:
    print(json.dumps({{"exit_codes": {{"ok": 0, "task_failure": 1}}, "providers": ["mock"], "harness": "loom"}})); sys.exit(0)
print(os.environ["LOOM_FAKE_JSON"]); sys.exit(1)
"""


@pytest.mark.parametrize("payload,steps", [
    ('{"retryable": true, "stop_class": "task"}', 3),
    ('{"retryable": false, "stop_class": "policy"}', 1),
    ('{"stop_class": "task"}', 1),  # old loom: field missing -> no retry
])
def test_state_loop_with_real_adapter_follows_retryable(tmp_path, monkeypatch, payload, steps):
    b = tmp_path / "loom"
    b.write_text(_INTEG.format(py=sys.executable))
    b.chmod(0o755)
    monkeypatch.setenv("LOOM_FAKE_JSON", payload)
    recs = LoomStateLoop(LoomAdapter(str(b)), run_id="r", max_steps=3, checkpoint=False).run("g", verify=lambda r: True)
    assert len(recs) == steps
