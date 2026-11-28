"""CAS remote sync over rsync/ssh (stdlib + host ``rsync``/``ssh``).

Remote = ``host:path`` or a local directory (same code path; handy for tests). Remote layout:
``<remote>/objects/sha256/ab/<rest>`` + ``<remote>/refs/<namespace>/<name>``. Backend seam is
``_rsync`` (copy) and ``_run_on`` (run a command where the objects live); a MinIO backend would
replace those two.
"""
from __future__ import annotations

import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple

from . import cas, locations

__all__ = ["push", "pull", "verify"]


def _split(remote: str) -> Tuple[Optional[str], str]:
    host, sep, path = remote.partition(":")
    if sep and "/" not in host and host not in ("", ".", ".."):
        return host, path
    return None, remote


def _rsync(*args: str) -> None:
    subprocess.run(["rsync", "-a", *args], check=True)


def _run_on(remote: str, cmd: str) -> str:
    host, path = _split(remote)
    full = f"cd {shlex.quote(path)} && {cmd}"
    argv = ["ssh", host, full] if host else ["sh", "-c", full]
    return subprocess.run(argv, check=True, capture_output=True, text=True).stdout


def _shas(doc: Dict[str, object]) -> Set[str]:
    entries = doc.get("files") or doc.get("artifacts") or {}
    return {e["sha256"] for e in entries.values()}


def _rel(sha: str) -> str:
    return f"{sha[:2]}/{sha[2:]}"


def _under(name: str, ref: str) -> bool:
    return not ref or name == ref or name.startswith(ref.strip("/") + "/")


def push(remote: str, ref: str = "", ws=None) -> Dict[str, int]:
    """Send refs (under ``ref``, all by default), their manifests and blobs; skip existing objects."""
    refs = {n: s for n, s in cas.ref_list("", ws).items() if _under(n, ref)}
    shas: Set[str] = set()
    for sha in refs.values():
        shas.add(sha)
        shas |= _shas(cas.read_manifest(sha, ws))
    if not shas:
        return {"refs": 0, "objects": 0}
    root = cas._ws(ws) / "cas"
    with tempfile.NamedTemporaryFile("w", suffix=".lst") as f:
        f.write("".join(_rel(s) + "\n" for s in sorted(shas)))
        f.flush()
        _rsync("--ignore-existing", "--mkpath", f"--files-from={f.name}", f"{root}/sha256/", f"{remote}/objects/sha256/")
    if refs:
        with tempfile.NamedTemporaryFile("w", suffix=".lst") as f:
            f.write("".join(n + "\n" for n in sorted(refs)))
            f.flush()
            _rsync("--mkpath", f"--files-from={f.name}", f"{root}/refs/", f"{remote}/refs/")
        locations.record_many([(n, s, f"objects/sha256/{_rel(s)}") for n, s in refs.items()], label=remote, ws=ws)
    return {"refs": len(refs), "objects": len(shas)}


def _fetch(remote: str, root: Path, shas: List[str], tmp: str) -> int:
    want = [s for s in shas if not (root / "sha256" / _rel(s)).is_file()]
    if not want:
        return 0
    lst = Path(tmp) / "want.lst"
    lst.write_text("".join(_rel(s) + "\n" for s in want))
    _rsync("--ignore-existing", "--mkpath", f"--files-from={lst}", f"{remote}/objects/sha256/", f"{root}/sha256/")
    for s in want:
        got = cas._hash_file(root / "sha256" / _rel(s))
        if got != s:
            (root / "sha256" / _rel(s)).unlink()
            raise cas.CorruptBlobError(f"pulled object {s} hashed to {got}")
    return len(want)


def pull(remote: str, ref: str = "", ws=None) -> Dict[str, int]:
    """Fetch refs under ``ref`` (all by default) with their manifests and blobs; re-hash what arrives."""
    root = cas._ws(ws) / "cas"
    with tempfile.TemporaryDirectory() as tmp:
        refdir = Path(tmp) / "refs"
        _rsync("--mkpath", f"{remote}/refs/", f"{refdir}/")
        refs = {}
        for p in sorted(refdir.rglob("*")):
            name = p.relative_to(refdir).as_posix()
            if p.is_file() and _under(name, ref):
                refs[name] = p.read_text("utf-8").strip()
        n = _fetch(remote, root, sorted(set(refs.values())), tmp)
        shas: Set[str] = set()
        for m in refs.values():
            shas |= _shas(cas.read_manifest(m, ws))
        n += _fetch(remote, root, sorted(shas), tmp)
    for name, s in refs.items():
        cas.ref_set(name, s, ws)
    locations.record_many([(k, s, f"objects/sha256/{_rel(s)}") for k, s in refs.items()], label=remote, ws=ws)
    return {"refs": len(refs), "objects": n}


def verify(remote: str) -> Tuple[int, List[str]]:
    """Re-hash every remote object where it lives (sha256sum); return (checked, bad names)."""
    out = _run_on(remote, "cd objects/sha256 && find . -type f -exec sha256sum {} +")
    bad: List[str] = []
    n = 0
    for line in out.splitlines():
        digest, _, name = line.partition("  ")
        n += 1
        if name.replace("./", "", 1).replace("/", "") != digest:
            bad.append(name)
    return n, bad
