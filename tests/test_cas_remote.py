import hashlib
import shutil

import pytest

from nexus_lite import _db, cas, cas_remote, locations

pytestmark = pytest.mark.skipif(not shutil.which("rsync"), reason="needs host rsync")


@pytest.fixture
def two(tmp_path, monkeypatch):
    def use(name):
        w = tmp_path / name
        w.mkdir(exist_ok=True)
        monkeypatch.setenv("NEXUS_LITE_HOME", str(w))
        monkeypatch.setenv("NEXUS_LITE_DIR", str(w))
        _db.reset_init()
        _db.init(w)
        return w
    return use


def _tree(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    (d / "a.txt").write_text("alpha")
    (d / "b.txt").write_text("beta")
    _, msha = cas.manifest(d)
    return msha


def test_push_pull_roundtrip_and_verify(tmp_path, two):
    two("A")
    msha = _tree(tmp_path)
    cas.ref_set("proj/run1", msha)
    cas.ref_set("other/x", msha)
    remote = str(tmp_path / "remote")
    assert cas_remote.push(remote, "proj")["refs"] == 1
    assert (tmp_path / "remote" / "objects" / "sha256" / msha[:2] / msha[2:]).is_file()
    assert not (tmp_path / "remote" / "refs" / "other").exists()
    assert cas_remote.push(remote, "proj")["refs"] == 1  # idempotent
    assert cas_remote.verify(remote) == (3, [])
    assert locations.by_artifact_id("proj/run1")["locations"][remote].endswith(msha[2:])

    two("B")
    assert cas_remote.pull(remote)["objects"] == 3
    assert cas.ref_get("proj/run1") == msha
    for e in cas.read_manifest(msha)["files"].values():
        assert hashlib.sha256(cas.get(e["sha256"])).hexdigest() == e["sha256"]
    assert cas_remote.pull(remote)["objects"] == 0  # nothing missing


def test_verify_detects_corruption(tmp_path, two):
    two("A")
    cas.ref_set("p/r", _tree(tmp_path))
    remote = tmp_path / "remote"
    cas_remote.push(str(remote))
    victim = next(p for p in (remote / "objects").rglob("*") if p.is_file())
    victim.write_text("tampered")
    n, bad = cas_remote.verify(str(remote))
    assert n == 3 and len(bad) == 1


def test_pull_rejects_corrupt_blob(tmp_path, two):
    two("A")
    msha = _tree(tmp_path)
    cas.ref_set("p/r", msha)
    remote = tmp_path / "remote"
    cas_remote.push(str(remote))
    for s in cas.read_manifest(msha)["files"].values():
        (remote / "objects" / "sha256" / s["sha256"][:2] / s["sha256"][2:]).write_text("bad")
    two("B")
    with pytest.raises(cas.CorruptBlobError):
        cas_remote.pull(str(remote))


def test_push_nothing_is_noop(tmp_path, two):
    two("A")
    remote = tmp_path / "remote"
    assert cas_remote.push(str(remote)) == {"refs": 0, "objects": 0}
    cas.ref_set("p/r", _tree(tmp_path))
    assert cas_remote.push(str(remote), "nomatch") == {"refs": 0, "objects": 0}
    assert not remote.exists()
