"""
nexus_lite.stm — File-backed Short-Term Memory (`stm/1`) for nexus-lite.

STM = live working state (nexus wording). Follows the Nexus System STM principle:
- Files are the Source of Truth: one Markdown file per node at `<stm_root>/stm-<pid>/node/<id>.md`
  with `stm/1` YAML frontmatter (`schema: stm/1`, 21-char Crockford base32 IDs `p...`, `t...`, `s...`).
- SQLite (`lite.db`) is a rebuildable local index over the node files, never the primary store.
- Emits `<nexus_stm>` fenced briefs and JSON envelopes directly from the file-backed `stm/1` nodes.
"""

from __future__ import annotations

import datetime as _dt
import errno
import hashlib
import logging
import os
import secrets
import stat as _stat
import threading
from contextlib import contextmanager

try:  # POSIX cross-process lock; elsewhere next_seq falls back to the thread lock only
    import fcntl as _fcntl
except ImportError:  # pragma: no cover
    _fcntl = None
import time
from pathlib import Path
from typing import Any, Callable, Optional, Union

from .._db import connect, ensure_dot_nexus_gitignore, get_workspace, init

_STM_LOCK = threading.RLock()
_PROJECT_ID_CACHE: dict[Path, str] = {}
_LOGGED_SUBDIR_CONFLICTS: set[tuple[str, str, str, str]] = set()

SCHEMA = "stm/1"
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
BODY_LEN = 20
ID_LEN = 21
TYPES = {
    "p": "project",
    "f": "family",
    "s": "session",
    "a": "agent",
    "t": "task",
    "r": "run",
    "w": "workspace",
    "u": "user",
    "l": "lease",
    "m": "message",
    "g": "repo",
}
STATUSES = ("running", "needs-human", "done", "failed", "cancelled")
SENSITIVITIES = ("standard", "phi")
LEVELS = {"root": 0, "project": 0, "task": 1, "session": 1, "repo": 1}
MAX_SUMMARY = 160
_BODY_SET = frozenset(ALPHABET)


def _encode_bits(n: int) -> str:
    out: list[str] = []
    for _ in range(BODY_LEN):
        out.append(ALPHABET[n & 31])
        n >>= 5
    return "".join(reversed(out))


def is_valid_id(value: Any, kind: Optional[str] = None) -> bool:
    """Return True if value is a canonical 21-char `<type><20_crockford_base32>` ID."""
    if not isinstance(value, str) or len(value) != ID_LEN:
        return False
    t = value[0]
    if t not in TYPES or (kind is not None and t != kind):
        return False
    return all(c in _BODY_SET for c in value[1:])


def mint_id(kind: str = "t") -> str:
    """Mint a random 21-char Crockford base32 ID of type `kind`."""
    if kind not in TYPES:
        raise ValueError(f"Unsupported STM ID kind: {kind!r}")
    return kind + _encode_bits(secrets.randbits(100))


def derive_id(kind: str, *parts: str) -> str:
    """Deterministically derive a 21-char Crockford base32 ID of type `kind` from `parts`."""
    if kind not in TYPES:
        raise ValueError(f"Unsupported STM ID kind: {kind!r}")
    h = hashlib.sha256()
    for p in parts:
        h.update(str(p).encode("utf-8"))
        h.update(b"\x00")
    bits = int.from_bytes(h.digest()[:13], "big") >> 4  # top 100 bits
    return kind + _encode_bits(bits)


def node_id_for_task(task_id: str) -> str:
    """Return `task_id` if already a valid `t<20>` ID, else deterministically derive one."""
    if is_valid_id(task_id, "t"):
        return task_id
    return derive_id("t", "task", task_id)


def node_id_for_session(session_name: str) -> str:
    """Return `session_name` if already a valid `s<20>` ID, else deterministically derive one."""
    if is_valid_id(session_name, "s"):
        return session_name
    return derive_id("s", "session", session_name)


def _inspect_project_id(path: Path) -> tuple[str, Optional[str]]:
    """Return ``('valid', pid)``, ``('invalid', None)``, or ``('missing', None)`` for ``path``."""
    try:
        st = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return "missing", None
    except OSError:
        return "invalid", None
    if _stat.S_ISLNK(st.st_mode):
        try:
            st = os.stat(path)
        except OSError:
            return "invalid", None
    if not _stat.S_ISREG(st.st_mode):
        return "invalid", None
    try:
        cand = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return "invalid", None
    return ("valid", cand) if is_valid_id(cand, "p") else ("invalid", None)


def _read_valid_project_id(path: Path) -> Optional[str]:
    st, cand = _inspect_project_id(path)
    return cand if st == "valid" else None


def _read_commondir_file(git_dir: Path) -> Optional[Path]:
    """Resolve `<git_dir>/commondir` when present and non-empty."""
    commondir_file = git_dir / "commondir"
    if not commondir_file.is_file():
        return None
    try:
        cd_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not cd_raw:
        return None
    cd_line = cd_raw.splitlines()[0].strip()
    return (Path(cd_line) if Path(cd_line).is_absolute() else (git_dir / cd_line)).resolve()


def _read_core_worktree(common_dir: Path) -> Optional[Path]:
    """Return resolved `core.worktree` from `config.worktree` or `config` inside `common_dir`."""
    for name in ("config.worktree", "config"):
        cfg_path = common_dir / name
        if not cfg_path.is_file():
            continue
        try:
            lines = cfg_path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        in_core = False
        for raw_line in lines:
            line = raw_line.strip()
            if not line or line.startswith(("#", ";")):
                continue
            if line.startswith("[") and line.endswith("]"):
                in_core = line[1:-1].strip().lower() == "core"
                continue
            if in_core and "=" in line:
                key, val_raw = line.split("=", 1)
                if key.strip().lower() == "worktree":
                    val = val_raw.strip()
                    if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                        val = val[1:-1]
                    if val:
                        p = Path(val)
                        return (p if p.is_absolute() else (common_dir / p)).resolve()
    return None


def _resolve_git_worktree_roots(d: Path) -> Optional[tuple[Path, Path, bool]]:
    """Return ``(primary_root, common_dir, is_linked_worktree)`` for git dir ``d``, else ``None``."""
    dot_git = d / ".git"
    resolved_d = d.resolve()
    if dot_git.is_dir():
        resolved_dot_git = dot_git.resolve()
        common_dir = _read_commondir_file(dot_git)
        if common_dir is not None and common_dir != resolved_dot_git and common_dir.name == ".git":
            primary_root = common_dir.parent.resolve()
            return (primary_root, common_dir, primary_root != resolved_d)
        return (resolved_d, resolved_dot_git, False)

    if not dot_git.is_file():
        return None
    try:
        raw = dot_git.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    if not raw.startswith("gitdir:"):
        return None
    gd_raw = raw.split("gitdir:", 1)[1].splitlines()[0].strip()
    if not gd_raw:
        return None
    gd = (Path(gd_raw) if Path(gd_raw).is_absolute() else (resolved_d / gd_raw)).resolve()

    common_dir = _read_commondir_file(gd)
    if common_dir is None:
        if gd.parent.name == "worktrees" and gd.parent.parent.name == ".git":
            common_dir = gd.parent.parent.resolve()
        else:
            common_dir = gd

    if common_dir != gd and common_dir.name == ".git":
        primary_root = common_dir.parent.resolve()
        return (primary_root, common_dir, primary_root != resolved_d)
    if common_dir != gd:
        cw = _read_core_worktree(common_dir)
        if cw is not None:
            return (cw, common_dir, cw != resolved_d)
    return (resolved_d, common_dir, False)


def _is_lite_store_dir(path: Path) -> bool:
    """True when `path` is itself a `.nexus/` lite store dir (not a project root)."""
    if path.name == ".nexus":
        return True
    try:
        return path == get_workspace() and (path / "inbox").is_dir()
    except OSError:
        return False


def _read_winner_project_id(pid_path: Path) -> Optional[str]:
    """Read an already-created `project-id` file, tolerating a brief write window."""
    for attempt in range(10):
        cand = _read_valid_project_id(pid_path)
        if cand:
            return cand
        if attempt < 9:
            time.sleep(0.005)
    return None


def _persist_project_id_exclusive(
    pid_path: Path,
    pid: str,
    *,
    recheck: Optional[Callable[[], tuple[str, Optional[str]]]] = None,
) -> str:
    """Persist `pid` to `pid_path` using flock + os.link first-writer-wins; return winner on race."""
    payload = pid + "\n"

    def _write_once() -> str:
        st, existing = recheck() if recheck is not None else _inspect_project_id(pid_path)
        if st == "valid" and existing is not None:
            return existing
        if st == "invalid":
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(pid_path))

        tmp = pid_path.parent / f".{pid_path.name}.tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
        try:
            with open(tmp, "w", encoding="utf-8") as tf:
                tf.write(payload)
                tf.flush()
                os.fsync(tf.fileno())
            try:
                os.link(tmp, pid_path)
                return pid
            except FileExistsError:
                winner = _read_winner_project_id(pid_path)
                if winner:
                    return winner
                raise
            except OSError as exc:
                if exc.errno not in (errno.EPERM, errno.EXDEV, errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS):
                    raise
                if _fcntl is not None:
                    # .project-id.lock is held; verify absence then atomically replace.
                    if os.path.lexists(pid_path):
                        winner = _read_winner_project_id(pid_path)
                        if winner:
                            return winner
                        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(pid_path))
                    os.replace(tmp, pid_path)
                    return pid
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass

        # _fcntl unavailable and hardlink unsupported: fall back to O_CREAT|O_EXCL.
        try:
            fd = os.open(str(pid_path), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except FileExistsError:
            winner = _read_winner_project_id(pid_path)
            if winner:
                return winner
            raise
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        return pid

    if _fcntl is not None:
        lock_path = pid_path.parent / ".project-id.lock"
        with open(lock_path, "a+", encoding="utf-8") as lf:
            _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
            try:
                return _write_once()
            finally:
                _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)
    return _write_once()


def _resolve_git_repo_project_id(
    target_ws: Path,
    walk_dirs: list[Path],
    git_info: tuple[Path, Path, bool],
    *,
    persist: bool,
) -> str:
    """Resolve or mint/promote a project ID for a workspace inside an enclosing git repo."""
    primary_root, common_dir, _is_linked = git_info
    primary_checks = (
        primary_root / ".nexus" / "project-id",
        common_dir / "nexus" / "project-id",
        primary_root / ".nexus_project_id",
    )

    def _inspect_primary() -> tuple[str, Optional[str]]:
        for cand_path in primary_checks:
            st, cand = _inspect_project_id(cand_path)
            if st == "valid" and cand is not None:
                return "valid", cand
            if st == "invalid":
                return "invalid", None
        return "missing", None

    prim_state, primary_pid = _inspect_primary()
    primary_invalid = prim_state == "invalid"

    non_primary_candidates: list[Path] = []
    seen_non_primary: set[Path] = set()
    for d in walk_dirs:
        if d == primary_root:
            continue
        for p in (d / ".nexus" / "project-id", d / ".nexus_project_id"):
            if p not in seen_non_primary:
                seen_non_primary.add(p)
                non_primary_candidates.append(p)
    if _is_lite_store_dir(target_ws) and target_ws != primary_root / ".nexus":
        extra = target_ws / "project-id"
        if extra not in seen_non_primary:
            seen_non_primary.add(extra)
            non_primary_candidates.append(extra)

    found: list[tuple[Path, str]] = []
    for cand_path in non_primary_candidates:
        st, cand = _inspect_project_id(cand_path)
        if st == "valid" and cand is not None:
            found.append((cand_path, cand))

    if primary_pid is not None:
        for cand_path, other_pid in found:
            if other_pid != primary_pid:
                conflict_key = (str(primary_root), str(cand_path), other_pid, primary_pid)
                with _STM_LOCK:
                    already_logged = conflict_key in _LOGGED_SUBDIR_CONFLICTS
                    if not already_logged:
                        _LOGGED_SUBDIR_CONFLICTS.add(conflict_key)
                if not already_logged:
                    logging.getLogger(__name__).warning(
                        "Ignoring non-primary project-id %s at %s (primary %s uses %s)",
                        other_pid,
                        cand_path,
                        primary_root,
                        primary_pid,
                    )
        return primary_pid

    mint_nexus_dir = primary_root / ".nexus"
    if primary_invalid:
        with _STM_LOCK:
            cached = _PROJECT_ID_CACHE.get(mint_nexus_dir)
            if cached is None:
                cached = mint_id("p")
                _PROJECT_ID_CACHE[mint_nexus_dir] = cached
            return cached

    distinct_non_primary = {pid for _, pid in found}
    if len(distinct_non_primary) == 1:
        candidate_pid = next(iter(distinct_non_primary))
    else:
        with _STM_LOCK:
            candidate_pid = _PROJECT_ID_CACHE.get(mint_nexus_dir) or mint_id("p")

    if persist and primary_root.is_dir():
        try:
            mint_nexus_dir.mkdir(parents=True, exist_ok=True)
            winner = _persist_project_id_exclusive(
                mint_nexus_dir / "project-id",
                candidate_pid,
                recheck=_inspect_primary,
            )
            ensure_dot_nexus_gitignore(mint_nexus_dir)
            with _STM_LOCK:
                _PROJECT_ID_CACHE[mint_nexus_dir] = winner
            return winner
        except OSError:
            pass

    if len(distinct_non_primary) == 1:
        return candidate_pid
    with _STM_LOCK:
        return _PROJECT_ID_CACHE.setdefault(mint_nexus_dir, candidate_pid)


def resolve_project_id(
    workspace: Union[str, Path],
    *,
    persist: bool = True,
) -> str:
    """
    Resolve the canonical 21-char `p<20>` project ID for `workspace`:
    1. `NEXUS_PROJECT_ID` environment variable
    2. Inside a git repo (walking from workspace or parent of `.nexus/` to repo root):
       a. Primary root only: `<primary_root>/.nexus/project-id`, `<common_dir>/nexus/project-id`,
          `<primary_root>/.nexus_project_id`.
       b. If primary has none and a single distinct valid non-primary id exists on the walk,
          promote it to `<primary_root>/.nexus/project-id` (leaving the non-primary file untouched).
       c. Otherwise mint `mint_id('p')` at `<primary_root>/.nexus/project-id`.
    3. Outside any git repo: walk up <=6 levels checking `.nexus/project-id` and `.nexus_project_id`,
       else mint at `<workspace>/.nexus/project-id` (or `<workspace>/project-id` for a `.nexus/` dir).
    """
    env_pid = os.environ.get("NEXUS_PROJECT_ID", "").strip()
    if is_valid_id(env_pid, "p"):
        return env_pid

    target_ws = Path(workspace).resolve()
    start_dir = target_ws.parent if _is_lite_store_dir(target_ws) else target_ws
    walk_dirs: list[Path] = []
    git_info: Optional[tuple[Path, Path, bool]] = None
    cur = start_dir
    while True:
        walk_dirs.append(cur)
        git_info = _resolve_git_worktree_roots(cur)
        if git_info is not None:
            break
        if cur.parent == cur:
            break
        cur = cur.parent

    if git_info is not None:
        return _resolve_git_repo_project_id(target_ws, walk_dirs, git_info, persist=persist)

    mint_nexus_dir: Optional[Path] = None
    blocked_by_invalid = False

    # Outside git repos: walk up at most 6 directory levels, enforcing per-level precedence.
    cur = target_ws
    for _ in range(6):
        if _is_lite_store_dir(cur):
            st, cand = _inspect_project_id(cur / "project-id")
            if st == "valid" and cand is not None:
                return cand
            if st == "invalid":
                mint_nexus_dir = cur
                blocked_by_invalid = True
                break

        for cand_path in (cur / ".nexus" / "project-id", cur / ".nexus_project_id"):
            st, cand = _inspect_project_id(cand_path)
            if st == "valid" and cand is not None:
                return cand
            if st == "invalid":
                mint_nexus_dir = cur / ".nexus"
                blocked_by_invalid = True
                break
        if blocked_by_invalid:
            break

        if cur.parent == cur:
            break
        cur = cur.parent

    if mint_nexus_dir is None:
        mint_nexus_dir = target_ws if _is_lite_store_dir(target_ws) else (target_ws / ".nexus")
    with _STM_LOCK:
        pid = _PROJECT_ID_CACHE.get(mint_nexus_dir) or mint_id("p")
    if persist and not blocked_by_invalid and target_ws.is_dir():
        try:
            mint_nexus_dir.mkdir(parents=True, exist_ok=True)
            pid = _persist_project_id_exclusive(mint_nexus_dir / "project-id", pid)
            ensure_dot_nexus_gitignore(mint_nexus_dir)
            with _STM_LOCK:
                _PROJECT_ID_CACHE[mint_nexus_dir] = pid
            return pid
        except OSError:
            pass
    with _STM_LOCK:
        return _PROJECT_ID_CACHE.setdefault(mint_nexus_dir, pid)


def get_stm_root(workspace: Union[str, Path]) -> Path:
    """
    Return the STM root directory for `workspace`:
    - `$NEXUS_STM_DIR` if set
    - `~/.local/share/nexus/stm` if `stm-<pid>` already exists there
    - `<workspace>/stm` otherwise (self-contained workspace-local STM files)
    """
    env_stm = os.environ.get("NEXUS_STM_DIR", "").strip()
    if env_stm:
        return Path(env_stm).expanduser().resolve()

    target_ws = Path(workspace).resolve()
    pid = resolve_project_id(target_ws, persist=False)
    sys_stm = Path.home() / ".local" / "share" / "nexus" / "stm"
    if (sys_stm / f"stm-{pid}" / "node" / f"{pid}.md").is_file():
        return sys_stm
    return target_ws / "stm"


def get_project_stm_dir(workspace: Union[str, Path]) -> Path:
    """Return `<stm_root>/stm-<pid>` for `workspace`."""
    target_ws = Path(workspace).resolve()
    pid = resolve_project_id(target_ws, persist=True)
    return get_stm_root(target_ws) / f"stm-{pid}"


def _yaml_quote(val: str) -> str:
    cleaned = " ".join(str(val).splitlines()).strip()
    return "'" + cleaned.replace("'", "''") + "'"


def _safe_read_text(path: Path) -> str:
    """Read text from `path` with retry on transient FUSE/concurrency OSErrors."""
    for attempt in range(3):
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            if attempt < 2:
                time.sleep(0.02 * (attempt + 1))
    return ""


def _atomic_write_text(path: Path, content: str) -> None:
    """Write `content` to `path` safely across local POSIX and Google Drive FUSE mounts."""
    with _STM_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / f".{path.name}.tmp.{os.getpid()}.{threading.get_ident()}.{secrets.token_hex(4)}"
        try:
            tmp.write_text(content, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            try:
                path.write_text(content, encoding="utf-8")
            except OSError:
                pass


def dump_node_markdown(doc: dict[str, Any], body: str = "") -> str:
    """Serialize an `stm/1` node dictionary to YAML-frontmatter Markdown."""
    nid = str(doc["id"])
    kind = str(doc.get("kind", "task"))
    level = int(doc.get("level", LEVELS.get(kind, 1)))
    project = doc.get("project")
    parent = doc.get("parent")
    status = str(doc.get("status", "running"))
    if status == "completed":
        status = "done"
    elif status == "escalated":
        status = "needs-human"
    elif status not in STATUSES:
        status = "running"

    summary = " ".join(str(doc.get("summary") or "").splitlines()).strip()[:MAX_SUMMARY]
    summary_src = str(doc.get("summary_src") or "first-line")
    sensitivity = str(doc.get("sensitivity") or "standard")
    if sensitivity not in SENSITIVITIES:
        sensitivity = "standard"
    seq = int(doc.get("seq") or 1)
    updated = str(doc.get("updated") or _iso_now())
    valid_from = doc.get("valid_from") or updated
    invalid_at = doc.get("invalid_at")
    invalidated_by = doc.get("invalidated_by")
    agent = doc.get("agent")
    task_id_orig = doc.get("task_id")

    lines = [
        "---",
        f"schema: {SCHEMA}",
        f"id: {nid}",
        f"kind: {kind}",
        f"level: {level}",
        f"project: {project if project else 'null'}",
        f"parent: {parent if parent else 'null'}",
        f"status: {status}",
    ]
    if agent:
        lines.append(f"agent: {_yaml_quote(str(agent))}")
    if task_id_orig:
        lines.append(f"task_id: {_yaml_quote(str(task_id_orig))}")
    lines.extend(
        [
            f"summary: {_yaml_quote(summary)}",
            f"summary_src: {summary_src}",
            f"sensitivity: {sensitivity}",
            f"seq: {seq}",
            f"updated: {_yaml_quote(updated)}",
            f"valid_from: {_yaml_quote(str(valid_from))}",
            f"invalid_at: {_yaml_quote(str(invalid_at)) if invalid_at else 'null'}",
            f"invalidated_by: {_yaml_quote(str(invalidated_by)) if invalidated_by else 'null'}",
            "links: []",
            "pointers: []",
            "history: []",
            "prov: []",
            "---",
        ]
    )
    out = "\n".join(lines) + "\n"
    if body.strip():
        out += "\n" + body.strip() + "\n"
    return out


def parse_node_markdown(text: str) -> dict[str, Any]:
    """Parse an `stm/1` YAML-frontmatter Markdown file into a dictionary."""
    out: dict[str, Any] = {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return out
    body_start = len(lines)
    for i in range(1, len(lines)):
        raw = lines[i]
        trimmed = raw.strip()
        if trimmed == "---":
            body_start = i + 1
            break
        if not trimmed or trimmed.startswith("#") or raw.startswith((" ", "\t")):
            continue
        if ":" in raw:
            k, v = raw.split(":", 1)
            key = k.strip()
            val = v.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                inner = val[1:-1]
                if val[0] == "'":
                    inner = inner.replace("''", "'")
                out[key] = inner
            elif val in ("null", "~", ""):
                out[key] = None
            elif val == "[]":
                out[key] = []
            elif val.isdigit():
                out[key] = int(val)
            else:
                out[key] = val
    if body_start < len(lines):
        body = "\n".join(lines[body_start:]).strip()
        if body:
            out["body"] = body
    return out


def _iso_now(ts: Optional[float] = None) -> str:
    t = time.time() if ts is None else ts
    return _dt.datetime.fromtimestamp(t, tz=_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextmanager
def _seq_file_lock(proj_stm_dir: Path):
    """Exclusive flock on `<dir>/seq.lock` (cross-process); no-op without fcntl."""
    if _fcntl is None:
        yield
        return
    with open(proj_stm_dir / "seq.lock", "a+") as lf:
        _fcntl.flock(lf.fileno(), _fcntl.LOCK_EX)
        try:
            yield
        finally:
            _fcntl.flock(lf.fileno(), _fcntl.LOCK_UN)


def next_seq(proj_stm_dir: Path) -> int:
    """Issue the next monotonic sequence number for `proj_stm_dir` (`max(seq_file, disk_hwm) + 1`).

    Thread lock + cross-process flock (POSIX) around read-increment-write.
    """
    proj_stm_dir.mkdir(parents=True, exist_ok=True)
    with _STM_LOCK, _seq_file_lock(proj_stm_dir):
        seq_file = proj_stm_dir / "seq"
        hwm = 0
        if seq_file.is_file():
            try:
                hwm = int(_safe_read_text(seq_file).strip() or "0")
            except (ValueError, OSError):
                hwm = 0
        node_dir = proj_stm_dir / "node"
        if node_dir.is_dir():
            for p in list(node_dir.glob("*.md")):
                try:
                    raw = _safe_read_text(p)
                    if not raw:
                        continue
                    meta = parse_node_markdown(raw)
                    s = meta.get("seq")
                    if isinstance(s, int) and s > hwm:
                        hwm = s
                except OSError:
                    pass
        nxt = hwm + 1
        _atomic_write_text(seq_file, f"{nxt}\n")
        return nxt


def ensure_project_node(
    workspace: Union[str, Path],
    *,
    sensitivity: Optional[str] = None,
) -> dict[str, Any]:
    """Ensure `<stm_root>/stm-<pid>/node/<pid>.md` exists and return its metadata."""
    with _STM_LOCK:
        target_ws = Path(workspace).resolve()
        pid = resolve_project_id(target_ws, persist=True)
        proj_dir = get_project_stm_dir(target_ws)
        node_dir = proj_dir / "node"
        node_dir.mkdir(parents=True, exist_ok=True)
        root_path = node_dir / f"{pid}.md"

        sens = sensitivity or ("phi" if os.environ.get("NEXUS_SENSITIVITY", "").lower() == "phi" else "standard")
        if root_path.is_file():
            raw = _safe_read_text(root_path)
            if raw:
                existing = parse_node_markdown(raw)
                if existing and (sensitivity is None or existing.get("sensitivity") == sens):
                    return existing

        seq = next_seq(proj_dir)
        doc = {
            "id": pid,
            "kind": "project",
            "level": 0,
            "project": None,
            "status": "running",
            "summary": f"{target_ws.name}: active workspace",
            "summary_src": "template",
            "sensitivity": sens,
            "seq": seq,
            "updated": _iso_now(),
        }
        _atomic_write_text(root_path, dump_node_markdown(doc))
        return doc


def write_node(
    workspace: Union[str, Path],
    *,
    node_id: str,
    kind: str = "task",
    status: str = "running",
    summary: str = "",
    agent: Optional[str] = None,
    task_id: Optional[str] = None,
    sensitivity: Optional[str] = None,
    body: str = "",
    updated_ts: Optional[float] = None,
) -> dict[str, Any]:
    """
    Write or update a file-backed `stm/1` node at `<stm_root>/stm-<pid>/node/<node_id>.md`
    and refresh the L0 project root node headline `<stm_root>/stm-<pid>/node/<pid>.md`.
    """
    with _STM_LOCK:
        target_ws = Path(workspace).resolve()
        pid = resolve_project_id(target_ws, persist=True)
        proj_dir = get_project_stm_dir(target_ws)
        node_dir = proj_dir / "node"
        node_dir.mkdir(parents=True, exist_ok=True)

        ensure_project_node(target_ws, sensitivity=sensitivity)
        seq = next_seq(proj_dir)
        sens = sensitivity or ("phi" if os.environ.get("NEXUS_SENSITIVITY", "").lower() == "phi" else "standard")
        iso_ts = _iso_now(updated_ts)

        node_path = node_dir / f"{node_id}.md"
        valid_from = iso_ts
        if node_path.is_file():
            raw_prev = _safe_read_text(node_path)
            if raw_prev:
                prev = parse_node_markdown(raw_prev)
                if prev.get("valid_from"):
                    valid_from = str(prev["valid_from"])

        doc = {
            "id": node_id,
            "kind": kind,
            "level": LEVELS.get(kind, 1),
            "project": pid,
            "parent": pid,
            "status": status,
            "agent": agent,
            "task_id": task_id,
            "summary": summary,
            "summary_src": "first-line",
            "sensitivity": sens,
            "seq": seq,
            "updated": iso_ts,
            "valid_from": valid_from,
            "invalid_at": None,
        }
        _atomic_write_text(node_path, dump_node_markdown(doc, body=body))

        # Update project L0 summary line
        active_nodes = list_nodes(target_ws)
        n_tasks = sum(1 for n in active_nodes if n.get("kind") == "task")
        n_sess = sum(1 for n in active_nodes if n.get("kind") == "session")
        headline = f"{target_ws.name}: {len(active_nodes)} active ({n_tasks} tasks, {n_sess} sessions), last={node_id}"
        root_path = node_dir / f"{pid}.md"
        root_doc = {
            "id": pid,
            "kind": "project",
            "level": 0,
            "project": None,
            "status": "running",
            "summary": headline[:MAX_SUMMARY],
            "summary_src": "template",
            "sensitivity": sens,
            "seq": seq,
            "updated": iso_ts,
        }
        _atomic_write_text(root_path, dump_node_markdown(root_doc))
        return doc


def read_node(workspace: Union[str, Path], node_id: str) -> Optional[dict[str, Any]]:
    """Read a single `stm/1` node file from `<stm_root>/stm-<pid>/node/<node_id>.md`."""
    with _STM_LOCK:
        proj_dir = get_project_stm_dir(workspace)
        node_path = proj_dir / "node" / f"{node_id}.md"
        if not node_path.is_file():
            return None
        raw = _safe_read_text(node_path)
        if not raw:
            return None
        return parse_node_markdown(raw)


def list_nodes(
    workspace: Union[str, Path],
    *,
    kind: Optional[str] = None,
    include_invalid: bool = False,
) -> list[dict[str, Any]]:
    """
    Scan `<stm_root>/stm-<pid>/node/*.md` directly from disk (Files = Source of Truth).
    Excludes the project L0 root node `<pid>.md` unless `kind == 'project'`.
    Returns nodes sorted by `(seq, id)` descending.
    """
    with _STM_LOCK:
        target_ws = Path(workspace).resolve()
        pid = resolve_project_id(target_ws, persist=False)
        proj_dir = get_project_stm_dir(target_ws)
        node_dir = proj_dir / "node"
        if not node_dir.is_dir():
            return []

        out: list[dict[str, Any]] = []
        for p in list(node_dir.glob("*.md")):
            if p.name == f"{pid}.md" and kind != "project":
                continue
            raw = _safe_read_text(p)
            if not raw:
                continue
            meta = parse_node_markdown(raw)
            if not meta.get("id"):
                continue
            if not include_invalid and meta.get("invalid_at") not in (None, "", "null", "~"):
                continue
            if kind and meta.get("kind") != kind:
                continue
            out.append(meta)

        out.sort(key=lambda d: (int(d.get("seq") or 0), str(d.get("id") or "")), reverse=True)
        return out


def pack_brief(
    workspace: Union[str, Path],
    *,
    phi: bool = False,
    limit: int = 8,
) -> dict[str, Any]:
    """
    Build the structured `stm/1` brief dictionary natively in Python (no external binary required).
    Includes project L0 root summary and up to `limit` most recent active nodes.
    Redacts node summaries when `phi=True` or node sensitivity is `'phi'`.
    """
    target_ws = Path(workspace).resolve()
    pid = resolve_project_id(target_ws, persist=True)
    root_doc = ensure_project_node(target_ws, sensitivity="phi" if phi else None)
    nodes = list_nodes(target_ws, include_invalid=False)[: max(1, int(limit))]
    clamp_phi = bool(phi or root_doc.get("sensitivity") == "phi")

    packed_nodes: list[dict[str, Any]] = []
    for n in nodes:
        node_phi = clamp_phi or (n.get("sensitivity") == "phi")
        summary_val = "" if node_phi else str(n.get("summary") or "")
        packed_nodes.append(
            {
                "id": n.get("id"),
                "kind": n.get("kind", "task"),
                "status": n.get("status", "running"),
                "agent": n.get("agent"),
                "task_id": n.get("task_id"),
                "seq": n.get("seq", 1),
                "updated": n.get("updated"),
                "summary": summary_val,
            }
        )

    agents_md = target_ws / "AGENTS.md"
    agents_md_path = str(agents_md.resolve()) if agents_md.is_file() else ""
    headline = "[REDACTED:PHI]" if clamp_phi else str(root_doc.get("summary") or f"{target_ws.name}: active workspace")
    return {
        "schema": SCHEMA,
        "stm_available": True,
        "project_id": pid,
        "stm_dir": str(get_stm_root(target_ws)),
        "agents_md_path": agents_md_path,
        "sensitivity": "phi" if clamp_phi else str(root_doc.get("sensitivity") or "standard"),
        "headline": headline,
        "node_count": len(packed_nodes),
        "nodes": packed_nodes,
        "recent_nodes": packed_nodes,
    }


def format_fenced_brief(
    workspace: Union[str, Path],
    *,
    phi: bool = False,
    limit: int = 8,
) -> str:
    """Format the `<nexus_stm>` fenced prompt envelope natively in Python."""
    brief = pack_brief(workspace, phi=phi, limit=limit)
    lines = [
        f"<nexus_stm project=\"{brief['project_id']}\" sensitivity=\"{brief['sensitivity']}\">",
        f"project: {brief['project_id']} ({brief['sensitivity']})",
        f"headline: {brief['headline']}",
    ]
    for n in brief["nodes"]:
        ag = f" agent={n['agent']}" if n.get("agent") else ""
        lines.append(f"- [{n['id']}] ({n['kind']}/{n['status']}{ag}): {n['summary']}")
    lines.append("</nexus_stm>")
    return "\n".join(lines)


def stm_write(
    node_id: Optional[str] = None,
    *,
    kind: str = "task",
    status: str = "running",
    summary: str = "",
    agent: Optional[str] = None,
    task_id: Optional[str] = None,
    sensitivity: Optional[str] = None,
    body: str = "",
    workspace: Optional[Union[str, Path]] = None,
) -> dict[str, Any]:
    """Write or update a file-backed `stm/1` node directly on disk (`<stm_root>/stm-<pid>/node/<id>.md`)."""
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    nid = node_id or mint_id(kind[0] if kind and kind[0] in TYPES else "t")
    return write_node(
        target_ws,
        node_id=nid,
        kind=kind,
        status=status,
        summary=summary,
        agent=agent,
        task_id=task_id,
        sensitivity=sensitivity,
        body=body,
    )


def stm_read(
    node_id: str,
    *,
    workspace: Optional[Union[str, Path]] = None,
) -> Optional[dict[str, Any]]:
    """Read a single `stm/1` node file from `<stm_root>/stm-<pid>/node/<node_id>.md`."""
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    return read_node(target_ws, node_id)


def stm_list(
    *,
    kind: Optional[str] = None,
    include_invalid: bool = False,
    workspace: Optional[Union[str, Path]] = None,
) -> list[dict[str, Any]]:
    """Scan `<stm_root>/stm-<pid>/node/*.md` directly from disk (Files = Source of Truth)."""
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    return list_nodes(target_ws, kind=kind, include_invalid=include_invalid)


def stm_rebuild_index(workspace: Optional[Union[str, Path]] = None) -> int:
    """
    Rebuild the SQLite `tasks` index from the file-backed `stm/1` node files on disk.
    Follows the Nexus STM rule: Files are the truth; SQLite/index is rebuildable.
    """
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    nodes = list_nodes(target_ws, kind="task", include_invalid=False)
    count = 0
    with connect() as con:
        for n in nodes:
            tid = str(n.get("task_id") or n["id"])
            st_raw = str(n.get("status") or "running")
            if st_raw == "done":
                st_db = "completed"
            elif st_raw == "needs-human":
                st_db = "escalated"
            else:
                st_db = st_raw
            art_dir = target_ws / "artifacts" / tid
            con.execute(
                """
                INSERT OR IGNORE INTO tasks (id, caller, agent_cmd, status, rc, created_at, completed_at, artifact_dir)
                VALUES (?, 'stm', ?, ?, ?, ?, ?, ?);
                """,
                (
                    tid,
                    str(n.get("agent") or "worker"),
                    st_db,
                    0 if st_db == "completed" else (3 if st_db == "escalated" else None),
                    time.time(),
                    time.time() if st_db in ("completed", "escalated", "failed") else None,
                    str(art_dir),
                ),
            )
            count += 1
    return count


def stm_search(
    query: str,
    *,
    limit: int = 20,
    workspace: Optional[Union[str, Path]] = None,
) -> list[dict[str, Any]]:
    """Search `stm/1` nodes on disk by case-insensitive substring match over id, summary, kind, agent, and body."""
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    q = (query or "").strip().lower()
    nodes = list_nodes(target_ws, include_invalid=False)
    if not q:
        return nodes[: max(1, int(limit))]
    matched: list[dict[str, Any]] = []
    for n in nodes:
        hay = " ".join(
            str(n.get(k) or "") for k in ("id", "kind", "status", "agent", "task_id", "summary", "body")
        ).lower()
        if q in hay:
            matched.append(n)
            if len(matched) >= max(1, int(limit)):
                break
    return matched


def stm_pack(
    workspace: Optional[Union[str, Path]] = None,
    *,
    phi: bool = False,
    as_json: bool = True,
) -> Union[dict[str, Any], str]:
    """Pack the workspace `stm/1` short-term memory envelope natively in Python (`<nexus_stm>`)."""
    init()
    target_ws = Path(workspace).resolve() if workspace else get_workspace()
    if as_json:
        return pack_brief(target_ws, phi=phi)
    return format_fenced_brief(target_ws, phi=phi)
