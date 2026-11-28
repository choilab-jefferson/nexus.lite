"""`workspace(path)`: per-call workspace scope (contextvar), no env mutation, no lock."""
import os
import threading

import pytest

import nexus_lite
from nexus_lite import _db
from nexus_lite.memory import mtm


@pytest.fixture(autouse=True)
def base(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "base"))
    monkeypatch.setenv("NEXUS_LITE_HOME", str(tmp_path / "base"))
    monkeypatch.setenv("NEXUS_BUS_DIR", str(tmp_path / "envbus"))
    _db.reset_init()


def test_scope_sets_workspace_and_bus_dir_ignoring_env(tmp_path):
    with nexus_lite.workspace(tmp_path / "a") as ws:
        assert _db.get_workspace() == (tmp_path / "a").resolve() == ws
        assert _db.get_bus_dir() == ws / "bus"
    assert _db.get_workspace() == (tmp_path / "base").resolve()
    assert _db.get_bus_dir() == (tmp_path / "envbus").resolve()


def test_nested_restores(tmp_path):
    with _db.workspace(tmp_path / "a"):
        with _db.workspace(tmp_path / "b"):
            assert _db.get_workspace().name == "b"
        assert _db.get_workspace().name == "a"
    assert _db.get_workspace().name == "base"


def test_restores_on_exception(tmp_path):
    with pytest.raises(RuntimeError):
        with _db.workspace(tmp_path / "a"):
            raise RuntimeError
    assert _db.get_workspace().name == "base"


def test_threads_isolated_and_env_untouched(tmp_path):
    before = dict(os.environ)
    barrier = threading.Barrier(2)
    seen, errs = {}, []

    def run(name):
        try:
            with _db.workspace(tmp_path / name):
                barrier.wait(timeout=10)
                for i in range(5):
                    mtm.bus_send("t", f"{name}-{i}", sender=name)
                barrier.wait(timeout=10)
                seen[name] = sorted(m["content"] for m in mtm.bus_read("t"))
        except Exception as e:  # pragma: no cover
            errs.append(e)

    ts = [threading.Thread(target=run, args=(n,)) for n in ("a", "b")]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    assert not errs, errs
    for n in ("a", "b"):
        assert seen[n] == [f"{n}-{i}" for i in range(5)]
    assert dict(os.environ) == before
