from nexus_lite_private.glab_stamp import stamp_args, stamp_body

ENV = {"NEXUS_LITE_AGENT": "worker-1", "NEXUS_LITE_MODEL": "m1"}


def test_stamp_added():
    out = stamp_body("hello", ENV)
    assert out.startswith("hello") and "_Nexus Attribution_" in out
    assert "`worker-1`" in out and "`m1`" in out


def test_not_duplicated():
    once = stamp_body("hello", ENV)
    assert stamp_body(once, ENV) == once


def test_missing_agent_is_plain():
    assert stamp_body("hello", {}) == "hello"
    args = ["issue", "note", "1", "-m", "hi"]
    assert stamp_args(args, {}) == args


def test_body_verbs_stamped_both_forms():
    sep = stamp_args(["issue", "note", "1", "-m", "hi"], ENV)
    assert "_Nexus Attribution_" in sep[-1]
    eq = stamp_args(["mr", "create", "--description=hi", "-t", "x"], ENV)
    assert "_Nexus Attribution_" in eq[2] and eq[-1] == "x"


def test_non_body_verbs_passthrough():
    for args in (["issue", "list"], ["mr", "view", "1"], ["api", "x", "-d", "y"]):
        assert stamp_args(args, ENV) == args
