"""nexus_lite._db.connect(): ONE connection per db path for the whole process."""

import os
import threading

import pytest

from nexus_lite import _db


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "a"))
    _db.init()
    return tmp_path


def _con():
    with _db.connect() as c:
        return c


def test_same_thread_reuses_connection(ws):
    assert _con() is _con()


def test_commit_and_rollback_without_close(ws):
    with _db.connect() as c:
        c.execute("CREATE TABLE t (x)")
        c.execute("INSERT INTO t VALUES (1)")
    with pytest.raises(RuntimeError):
        with _db.connect() as c:
            c.execute("INSERT INTO t VALUES (2)")
            raise RuntimeError
    with _db.connect() as c:
        assert [r[0] for r in c.execute("SELECT x FROM t")] == [1]


def test_other_thread_shares_the_connection(ws):
    mine, box = _con(), []
    t = threading.Thread(target=lambda: box.append(_con()))
    t.start()
    t.join()
    assert box[0] is mine


def test_workspace_switch_gets_own_connection(ws, monkeypatch):
    a = _con()
    monkeypatch.setenv("NEXUS_LITE_DIR", str(ws / "b"))
    _db.init()
    b = _con()
    assert a is not b
    monkeypatch.setenv("NEXUS_LITE_DIR", str(ws / "a"))
    assert _con() is a


def test_reopens_when_db_replaced_or_deleted(ws):
    first = _con()
    p = _db.get_db_path()
    for f in (p, p.with_name("lite.db-wal"), p.with_name("lite.db-shm")):
        if f.exists():
            os.unlink(f)
    _db.init(force=True)
    second = _con()
    assert second is not first
    with _db.connect() as c:  # usable, schema present
        c.execute("SELECT 1 FROM messages LIMIT 1")


def test_nested_call_joins_outer_transaction(ws):
    with _db.connect() as outer:
        outer.execute("CREATE TABLE n (x)")
        with pytest.raises(RuntimeError):
            with _db.connect() as inner:
                assert inner is outer
                raise RuntimeError
    with _db.connect() as c:  # the inner failure was handled in the outer block: outer commits
        assert c.execute("SELECT count(*) FROM sqlite_master WHERE name='n'").fetchone()[0] == 1


def test_wal_kept_between_calls(ws):
    with _db.connect() as c:
        c.execute("CREATE TABLE w (x)")
        c.execute("INSERT INTO w VALUES (1)")
    assert _db.get_db_path().with_name("lite.db-wal").exists()


def test_fd_count_bounded(ws):
    fds = lambda: len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0  # noqa: E731
    _con()
    base = fds()
    for _ in range(200):
        _con()
    assert fds() == base


def test_threads_share_one_connection_and_fd_count_stays_flat(ws, monkeypatch):
    import sqlite3

    opened = []
    real = sqlite3.connect
    monkeypatch.setattr(_db.sqlite3, "connect", lambda *a, **k: opened.append(a) or real(*a, **k))
    _db._close_all()
    fds = lambda: len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else 0  # noqa: E731
    with _db.connect() as c:
        c.execute("CREATE TABLE IF NOT EXISTS cnt (x)")
    base = fds()
    seen = set()

    def work():
        for _ in range(25):
            with _db.connect() as c:
                c.execute("INSERT INTO cnt VALUES (1)")
                seen.add(id(c))

    ts = [threading.Thread(target=work) for _ in range(32)]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    assert len(opened) == 1 and len(seen) == 1
    assert fds() == base
    with _db.connect() as c:
        assert c.execute("SELECT count(*) FROM cnt").fetchone()[0] == 32 * 25


def test_close_all_never_closes_a_connection_another_thread_is_using(ws):
    """Test teardown calling _close_all() while a leaked thread is mid-transaction crashed the xdist worker
    (seen in CI). The busy connection is forgotten, not closed; the next use reopens."""
    inside, done, box = threading.Event(), threading.Event(), []

    def hold():
        with _db.connect() as c:
            box.append(c)
            inside.set()
            done.wait(5)
            box.append(c.execute("SELECT 1").fetchone()[0])  # still open under its holder

    t = threading.Thread(target=hold)
    t.start()
    assert inside.wait(5)
    _db._close_all()
    fresh = _con()
    done.set()
    t.join(5)
    assert box[1] == 1
    assert fresh is not box[0]


def test_close_all_closes_an_idle_connection(ws):
    old = _con()
    _db._close_all()
    with pytest.raises(Exception):
        old.execute("SELECT 1")
    assert _con() is not old


class _FlakyCon:
    """Stands in for a connection whose journal-mode switch is refused ``fails`` times (a concurrent first init)."""

    def __init__(self, fails, mode="delete"):
        self.fails, self.mode, self.writes = fails, mode, 0

    def execute(self, sql):
        import sqlite3

        if sql.startswith("PRAGMA journal_mode;"):
            return type("R", (), {"fetchone": lambda _s: (self.mode,)})()
        if self.fails:
            self.fails -= 1
            raise sqlite3.OperationalError("database is locked")
        self.writes += 1
        self.mode = "wal"


def test_enable_wal_retries_while_another_connection_switches_the_mode():
    con = _FlakyCon(fails=3)
    _db._enable_wal(con)
    assert con.mode == "wal" and con.fails == 0


def test_enable_wal_skips_the_write_when_already_wal():
    con = _FlakyCon(fails=99, mode="wal")
    _db._enable_wal(con)
    assert con.writes == 0


def test_enable_wal_gives_up_after_the_timeout_and_ignores_other_errors():
    import sqlite3

    with pytest.raises(sqlite3.OperationalError, match="locked"):
        _db._enable_wal(_FlakyCon(fails=10**6), timeout=0.05)

    class Broken:
        def execute(self, sql):
            raise sqlite3.OperationalError("disk I/O error")

    with pytest.raises(sqlite3.OperationalError, match="disk I/O"):
        _db._enable_wal(Broken())


def test_concurrent_first_init_never_fails(tmp_path, monkeypatch):
    errs = []
    for i in range(20):
        monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / f"w{i}"))
        _db.reset_init()
        bar = threading.Barrier(6)

        def go():
            bar.wait()
            try:
                _db.init()
            except Exception as e:  # noqa: BLE001
                errs.append(repr(e))

        ts = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in ts]
        [t.join() for t in ts]
    assert not errs
