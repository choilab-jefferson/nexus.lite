"""nexus_lite.store: Store on the sqlite backend."""

import time

import pytest

from nexus_lite.store import SqliteStore


@pytest.fixture
def st(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path))
    return SqliteStore()


def test_get_set_overwrite(st):
    assert st.get("a") is None
    assert st.set("a", "1") is True
    assert st.set("a", "2") is True
    assert st.get("a") == "2"


def test_set_nx(st):
    assert st.set("k", "1", nx=True) is True
    assert st.set("k", "2", nx=True) is False
    assert st.get("k") == "1"


def test_ttl_expiry_get_nx_rows_sweep(st):
    st.set("t", "v", ttl=0.05)
    st.set("keep", "v")
    assert st.get("t") == "v"
    time.sleep(0.1)
    assert st.get("t") is None
    assert [k for k, _ in st.rows()] == ["keep"]
    assert st.set("t", "new", nx=True) is True  # expired key counts as absent
    st.set("t2", "v", ttl=0.05)
    time.sleep(0.1)
    assert st.sweep_expired() == 1
    assert st.sweep_expired() == 0


def test_cas_row(st):
    assert st.cas_row("c", None, "1") is True
    assert st.cas_row("c", None, "2") is False
    assert st.cas_row("c", "x", "2") is False
    assert st.cas_row("c", "1", "2") is True
    assert st.get("c") == "2"
    st.set("e", "v", ttl=0.05)
    time.sleep(0.1)
    assert st.cas_row("e", "v", "w") is False  # expired: not live
    assert st.cas_row("e", None, "w") is True


def test_rows_prefix_ordered(st):
    for k in ("b:2", "a:1", "b:1", "c%", "c_"):
        st.set(k, k.upper())
    assert st.rows("b:") == [("b:1", "B:1"), ("b:2", "B:2")]
    assert st.rows("c%") == [("c%", "C%")]  # prefix is literal, not a LIKE pattern
    assert len(st.rows()) == 5


def test_custom_connect_factory(tmp_path):
    import contextlib
    import sqlite3

    calls = []

    @contextlib.contextmanager
    def connect():
        calls.append(1)
        con = sqlite3.connect(str(tmp_path / "x.db"))
        try:
            with con:
                yield con
        finally:
            con.close()

    s = SqliteStore(connect)
    s.set("a", "1")
    assert s.get("a") == "1" and calls


def test_delete(st):
    assert st.delete("k") is False
    st.set("k", "v")
    assert st.delete("k") is True and st.get("k") is None
    st.set("e", "v", ttl=-1)
    assert st.delete("e") is True


def test_kv_update_creates_updates_and_retries(st):
    from nexus_lite.store import kv_update
    assert kv_update(st, "j", lambda o: {"n": 1} if o is None else o) == {"n": 1}
    assert kv_update(st, "j", lambda o: {"n": o["n"] + 1}) == {"n": 2}
    assert st.get("j") == '{"n": 2}'
    seen = []

    def racing(o):  # another writer lands between our read and our write, once
        if not seen:
            seen.append(1)
            st.set("j", '{"n": 10}')
        return {"n": o["n"] + 1}
    assert kv_update(st, "j", racing) == {"n": 11}
    assert st.get("j") == '{"n": 11}'


def test_kv_update_ttl_on_create(st):
    from nexus_lite.store import kv_update
    kv_update(st, "t", lambda o: {"a": 1}, ttl=-1)
    assert st.get("t") is None


def test_kv_update_gives_up_when_always_contended(st):
    from nexus_lite.store import kv_update
    st.set("c", "1")

    def always(o):
        st.set("c", str(o + 1))
        return o
    with pytest.raises(RuntimeError):
        kv_update(st, "c", always, attempts=3)


def test_kv_update_none_writes_nothing(st):
    from nexus_lite.store import kv_update
    kv_update(st, "k", lambda o: {"a": 1})
    assert kv_update(st, "k", lambda o: None) is None
    assert st.get("k") == '{"a": 1}'
    assert kv_update(st, "missing", lambda o: None) is None
    assert st.get("missing") is None
