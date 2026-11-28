import threading

import pytest

from nexus_lite.pty.protocol import sock_lock


def test_nested_hold_in_one_thread_does_not_block(tmp_path):
    s = str(tmp_path / "s.sock")
    with sock_lock(s, timeout=0.3):
        with sock_lock(s, timeout=0.3):
            with sock_lock(s, timeout=0.3):
                pass
        # still held after the inner exits: another thread cannot take it
        out = []
        t = threading.Thread(target=lambda: out.append(_try(s)))
        t.start(); t.join()
        assert out == ["timeout"]
    out = []
    t = threading.Thread(target=lambda: out.append(_try(s)))
    t.start(); t.join()
    assert out == ["ok"]


def _try(s):
    try:
        with sock_lock(s, timeout=0.3):
            return "ok"
    except TimeoutError:
        return "timeout"


def test_exception_inside_nested_releases(tmp_path):
    s = str(tmp_path / "s.sock")
    with pytest.raises(ValueError):
        with sock_lock(s, timeout=0.3):
            with sock_lock(s, timeout=0.3):
                raise ValueError
    with sock_lock(s, timeout=0.3):
        pass
