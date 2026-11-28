"""A sender may be a structured address (`uid/project/iid`); it is never a file name."""

from pathlib import Path

import pytest

from nexus_lite import _db, pty
from nexus_lite.memory import mtm
from nexus_lite.protocol import parse_pointer_line, validate_sender

ADDR = "alice/proj/claude.1"


@pytest.fixture(autouse=True)
def ws(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    monkeypatch.setenv("NEXUS_LITE_HOME", str(w))
    monkeypatch.setenv("NEXUS_LITE_DIR", str(w))
    monkeypatch.setenv("NEXUS_LITE_SOCK_DIR", str(tmp_path / "socks"))
    _db.reset_init()
    return w


@pytest.fixture
def injected(monkeypatch):
    log = []
    monkeypatch.setattr(pty, "list_sessions", lambda: [{"name": "peer", "sock": "/s/peer", "alive": True}])
    monkeypatch.setattr(mtm, "_inject", lambda name, line: log.append((name, line)))
    return log


def test_sender_with_slash_round_trips(ws, injected):
    res = mtm.bus_send("peer", "hello there", sender=ADDR)
    assert res["sender"] == ADDR
    # frontmatter keeps the address as is
    fm = Path(res["path"]).read_text(encoding="utf-8")
    assert f"\nsender: {ADDR}\n" in fm
    # the injected pointer line still parses
    (name, line), = injected
    assert name == "peer"
    parsed = parse_pointer_line(line)
    assert parsed["id"] == res["id"] and parsed["path"] == res["path"]
    # DB / read path returns the address
    (m,) = mtm.bus_read(target="peer")
    assert m["sender"] == ADDR and m["content"].strip() == "hello there"
    # no file or directory was created from the sender
    assert not list(ws.rglob("alice"))
    assert [p.name for p in (ws / "inbox").iterdir()] == [f"{res['id']}.md"]


@pytest.mark.parametrize("bad", ["", ".", "..", "a\nb", "a\rb", "a\x00b", "x\\y", "uid/p\nsender: evil"])
def test_bad_sender_rejected(bad):
    with pytest.raises(ValueError):
        validate_sender(bad)
    with pytest.raises(ValueError):
        mtm.bus_send("peer", "x", sender=bad)


def test_sender_must_be_str():
    with pytest.raises(TypeError):
        validate_sender(None)


@pytest.mark.parametrize("target", ["a/b", "../x", "uid/project/iid"])
def test_target_with_slash_still_rejected(target):
    with pytest.raises(ValueError):
        mtm.bus_send(target, "x", sender=ADDR)
