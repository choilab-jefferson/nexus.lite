"""Detached compute contract: ``submit`` / ``status`` / ``fetch`` / ``cancel`` over any backend.

A backend that implements the four verbs is a *job backend*. Every run gets a persisted record (run id, backend,
remote job id, state, rc), so a context end or a restart loses nothing: ``status`` and ``fetch`` need only the run id.
Results are pulled, never pushed. Backends come from the plugin hook in ``nexus_lite.compute`` (entry point group
``nexus_lite.compute_backends`` or an installed ``nexus_lite_private``) or from ``register_backend``; this module
names no scheduler, host or path.

Backend verbs (all plain data, stdlib only):

* ``submit(script, inputs, resources) -> str``: start the job, return the backend's own job id.
* ``status(remote_id) -> {"state": State, "rc": int | None}``.
* ``fetch(remote_id, dest) -> list[str]``: copy outputs into the directory ``dest``, return the file names.
* ``cancel(remote_id) -> None``.

Records live in ``<workspace>/compute/runs/<run_id>.json`` (override: ``$NEXUS_LITE_COMPUTE_DIR``), written atomically.
A terminal state (done, failed, cancelled) is never overwritten by a later poll.
"""
from __future__ import annotations

import enum
import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Optional

from ._db import get_workspace


class State(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


TERMINAL = frozenset({State.DONE, State.FAILED, State.CANCELLED})

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REGISTERED: dict[str, Any] = {}


class ComputeJobError(RuntimeError):
    """Unknown backend/run, a backend without the contract, or a malformed backend answer."""


@dataclass
class RunRecord:
    run_id: str
    backend: str
    remote_id: str = ""
    state: str = State.QUEUED.value
    rc: Optional[int] = None
    created_at: float = 0.0
    updated_at: float = 0.0
    outputs: list = field(default_factory=list)

    def __post_init__(self) -> None:
        self.state = State(self.state).value  # reject unknown states early

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "RunRecord":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known})


def register_backend(name: str, backend: Any) -> None:
    """Register a job backend in-process (tests, embedding applications). Plugins use the discovery hook instead."""
    _REGISTERED[name.strip().lower()] = backend


def unregister_backend(name: str) -> None:
    _REGISTERED.pop(name.strip().lower(), None)


def _is_job_backend(obj: Any) -> bool:
    return all(callable(getattr(obj, v, None)) for v in ("submit", "status", "fetch", "cancel"))


def job_backends() -> dict[str, Any]:
    """Backends that implement the contract: plugin targets (see ``nexus_lite.compute``) plus registered ones."""
    from .compute import backend_targets

    out = {n: b for n, b in backend_targets().items() if _is_job_backend(b)}
    out.update({n: b for n, b in _REGISTERED.items() if _is_job_backend(b)})
    return out


def _backend(name: str) -> Any:
    found = job_backends()
    b = found.get((name or "").strip().lower())
    if b is None:
        raise ComputeJobError(f"Unknown job backend {name!r}; available: {', '.join(sorted(found)) or 'none'}")
    return b


def runs_dir() -> Path:
    env = os.environ.get("NEXUS_LITE_COMPUTE_DIR")
    d = Path(env) if env else get_workspace() / "compute" / "runs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(run_id: str) -> Path:
    if not _ID_RE.match(run_id or ""):
        raise ComputeJobError(f"invalid run_id: {run_id!r}")
    return runs_dir() / f"{run_id}.json"


def _save(rec: RunRecord) -> None:
    rec.updated_at = time.time()
    path = _path(rec.run_id)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(rec.to_dict(), sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def load(run_id: str) -> RunRecord:
    try:
        return RunRecord.from_dict(json.loads(_path(run_id).read_text(encoding="utf-8")))
    except FileNotFoundError:
        raise ComputeJobError(f"unknown run_id: {run_id!r}") from None


def list_runs() -> list[RunRecord]:
    out = []
    for p in sorted(runs_dir().glob("*.json")):
        try:
            out.append(RunRecord.from_dict(json.loads(p.read_text(encoding="utf-8"))))
        except (ValueError, TypeError, OSError):
            continue  # a corrupt record never hides the others
    return out


def submit(target: str, script: str, inputs: Optional[dict] = None, resources: Optional[dict] = None) -> RunRecord:
    """Start a job on ``target``; the record is written before returning, so the run is tracked from here on."""
    backend = _backend(target)
    remote_id = backend.submit(script, dict(inputs or {}), dict(resources or {}))
    if not isinstance(remote_id, str) or not remote_id:
        raise ComputeJobError(f"backend {target!r} submit returned no job id")
    now = time.time()
    rec = RunRecord(run_id=uuid.uuid4().hex[:12], backend=target.strip().lower(), remote_id=remote_id,
                    created_at=now, updated_at=now)
    _save(rec)
    return rec


def status(run_id: str) -> RunRecord:
    """Poll the backend and persist the answer. A terminal record is returned as is (no backend call)."""
    rec = load(run_id)
    if State(rec.state) in TERMINAL:
        return rec
    ans = _backend(rec.backend).status(rec.remote_id)
    try:
        rec.state = State((ans or {})["state"]).value
    except (KeyError, ValueError, TypeError):
        raise ComputeJobError(f"backend {rec.backend!r} status gave an invalid state: {ans!r}") from None
    rc = (ans or {}).get("rc")
    rec.rc = rc if isinstance(rc, int) else None
    _save(rec)
    return rec


def fetch(run_id: str, dest: Any) -> RunRecord:
    """Pull the outputs of a finished run into ``dest``. Refuses a run that is not terminal."""
    rec = status(run_id)
    if State(rec.state) not in TERMINAL:
        raise ComputeJobError(f"run {run_id} is {rec.state}; fetch needs a terminal state")
    d = Path(dest)
    d.mkdir(parents=True, exist_ok=True)
    rec.outputs = [str(n) for n in _backend(rec.backend).fetch(rec.remote_id, str(d))]
    _save(rec)
    return rec


def cancel(run_id: str) -> RunRecord:
    """Cancel a run that is not terminal; on a terminal run it is a no-op."""
    rec = load(run_id)
    if State(rec.state) in TERMINAL:
        return rec
    _backend(rec.backend).cancel(rec.remote_id)
    rec.state = State.CANCELLED.value
    _save(rec)
    return rec
