"""Detached compute contract (submit/status/fetch/cancel) with a fake backend and plugin discovery."""
import pytest

from nexus_lite import compute, compute_jobs as cj


class FakeBackend:
    def __init__(self):
        self.state, self.rc, self.cancelled, self.calls = "queued", None, [], []

    def submit(self, script, inputs, resources):
        self.calls.append(("submit", script, inputs, resources))
        return "job-7"

    def status(self, remote_id):
        self.calls.append(("status", remote_id))
        return {"state": self.state, "rc": self.rc}

    def fetch(self, remote_id, dest):
        (__import__("pathlib").Path(dest) / "out.txt").write_text("hi")
        return ["out.txt"]

    def cancel(self, remote_id):
        self.cancelled.append(remote_id)


@pytest.fixture
def fake(monkeypatch, tmp_path):
    monkeypatch.setenv("NEXUS_LITE_COMPUTE_DIR", str(tmp_path / "runs"))
    compute._load_backends.cache_clear()
    b = FakeBackend()
    cj.register_backend("Fake", b)
    yield b
    cj.unregister_backend("fake")
    compute._load_backends.cache_clear()


def test_lifecycle_and_persistence(fake, tmp_path):
    rec = cj.submit("fake", "echo hi", {"a": "b"}, {"cpus": 2})
    assert rec.remote_id == "job-7" and rec.state == "queued"
    assert ("submit", "echo hi", {"a": "b"}, {"cpus": 2}) in fake.calls
    # a fresh read needs only the run id (restart-safe)
    assert cj.load(rec.run_id).remote_id == "job-7"
    fake.state = "running"
    assert cj.status(rec.run_id).state == "running"
    with pytest.raises(cj.ComputeJobError, match="terminal"):
        cj.fetch(rec.run_id, tmp_path / "o")
    fake.state, fake.rc = "done", 0
    done = cj.status(rec.run_id)
    assert done.state == "done" and done.rc == 0
    n = len(fake.calls)
    fake.state = "failed"
    assert cj.status(rec.run_id).state == "done" and len(fake.calls) == n  # terminal is sticky, no poll
    out = cj.fetch(rec.run_id, tmp_path / "o")
    assert out.outputs == ["out.txt"] and (tmp_path / "o" / "out.txt").read_text() == "hi"
    assert [r.run_id for r in cj.list_runs()] == [rec.run_id]


def test_cancel(fake):
    rec = cj.submit("fake", "x")
    assert cj.cancel(rec.run_id).state == "cancelled" and fake.cancelled == ["job-7"]
    assert cj.cancel(rec.run_id).state == "cancelled" and fake.cancelled == ["job-7"]  # no-op when terminal


def test_errors(fake):
    with pytest.raises(cj.ComputeJobError, match="Unknown job backend"):
        cj.submit("nope", "x")
    with pytest.raises(cj.ComputeJobError, match="unknown run_id"):
        cj.status("missing")
    with pytest.raises(cj.ComputeJobError, match="invalid run_id"):
        cj.load("../etc")
    cj.register_backend("half", type("H", (), {"submit": lambda *a: "1"})())
    assert "half" not in cj.job_backends()  # needs all four verbs
    fake.state = "bogus"
    rec = cj.submit("fake", "x")
    with pytest.raises(cj.ComputeJobError, match="invalid state"):
        cj.status(rec.run_id)


def test_plugin_discovery_entry_point(monkeypatch, tmp_path):
    monkeypatch.setenv("NEXUS_LITE_COMPUTE_DIR", str(tmp_path / "runs"))
    import importlib.metadata as md

    class EP:
        name = "plug"
        def load(self):
            return FakeBackend()

    monkeypatch.setattr(md, "entry_points", lambda group=None: [EP()] if group == compute.BACKEND_GROUP else [])
    compute._load_backends.cache_clear()
    try:
        assert "plug" in cj.job_backends()
        assert cj.submit("plug", "x").backend == "plug"
    finally:
        compute._load_backends.cache_clear()
