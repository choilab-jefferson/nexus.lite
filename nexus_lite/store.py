"""
nexus_lite.store - the kernel key-value store contract (Store) and its sqlite backend.
The bus is the file bus (`nexus_lite.filebus` / `mtm`), not this module.

lite owns the Protocol and the SQL. A host (e.g. nexus core) passes its own connection
factory, so its fs guard and migrations stay with the host; the default factory is
`_db.connect`. A factory is a zero-arg callable returning a context manager that yields a
sqlite3 connection and commits on exit (the `_db.connect` shape). Stdlib only.
"""

from __future__ import annotations

import json
import time
from typing import Any, Callable, ContextManager, Optional, Protocol

from . import _db

Connect = Callable[[], ContextManager[Any]]


class Store(Protocol):
    def get(self, key: str) -> Optional[str]:
        """Value of a live key, else None."""

    def set(self, key: str, value: str, nx: bool = False, ttl: Optional[float] = None) -> bool:
        """Write key (expires after ttl seconds if given). With nx, write only if the key is
        absent or expired. Returns whether it wrote."""

    def cas_row(self, key: str, expect: Optional[str], new: str) -> bool:
        """Set key to `new` iff its live value equals `expect` (None = absent). Returns whether it set."""

    def delete(self, key: str) -> bool:
        """Remove key (live or expired). Returns whether a row was removed."""

    def rows(self, prefix: str = "") -> list[tuple[str, str]]:
        """Live (key, value) pairs whose key starts with prefix, ordered by key."""

    def sweep_expired(self) -> int:
        """Delete expired keys; returns how many."""


_SCHEMA = (
    "CREATE TABLE IF NOT EXISTS store_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires REAL);",
)

_LIVE = "(expires IS NULL OR expires > ?)"


class SqliteStore:
    """Store over sqlite3."""

    def __init__(self, connect: Connect = _db.connect):
        self._connect = connect
        with connect() as con:
            for sql in _SCHEMA:
                con.execute(sql)


    def get(self, key: str) -> Optional[str]:
        with self._connect() as con:
            r = con.execute(f"SELECT value FROM store_kv WHERE key = ? AND {_LIVE};", (key, time.time())).fetchone()
        return r[0] if r else None

    def set(self, key: str, value: str, nx: bool = False, ttl: Optional[float] = None) -> bool:
        now = time.time()
        exp = now + ttl if ttl is not None else None
        with self._connect() as con:
            if nx:
                con.execute("DELETE FROM store_kv WHERE key = ? AND expires <= ?;", (key, now))
                return con.execute(
                    "INSERT OR IGNORE INTO store_kv (key, value, expires) VALUES (?, ?, ?);", (key, value, exp)
                ).rowcount == 1
            con.execute("INSERT OR REPLACE INTO store_kv (key, value, expires) VALUES (?, ?, ?);", (key, value, exp))
        return True

    def cas_row(self, key: str, expect: Optional[str], new: str) -> bool:
        now = time.time()
        with self._connect() as con:
            if expect is None:
                con.execute("DELETE FROM store_kv WHERE key = ? AND expires <= ?;", (key, now))
                return con.execute(
                    "INSERT OR IGNORE INTO store_kv (key, value) VALUES (?, ?);", (key, new)
                ).rowcount == 1
            return con.execute(
                f"UPDATE store_kv SET value = ? WHERE key = ? AND value = ? AND {_LIVE};", (new, key, expect, now)
            ).rowcount == 1

    def delete(self, key: str) -> bool:
        with self._connect() as con:
            return con.execute("DELETE FROM store_kv WHERE key = ?;", (key,)).rowcount == 1

    def delete_if(self, key: str, value: str) -> bool:
        """Delete only while the row still holds `value` (release a claim you still own). Not in the Store protocol."""
        with self._connect() as con:
            return con.execute("DELETE FROM store_kv WHERE key = ? AND value = ?;", (key, value)).rowcount == 1

    def rows(self, prefix: str = "") -> list[tuple[str, str]]:
        with self._connect() as con:
            cur = con.execute(
                f"SELECT key, value FROM store_kv WHERE substr(key, 1, ?) = ? AND {_LIVE} ORDER BY key;",
                (len(prefix), prefix, time.time()),
            )
            return [(r[0], r[1]) for r in cur.fetchall()]

    def sweep_expired(self) -> int:
        with self._connect() as con:
            return con.execute("DELETE FROM store_kv WHERE expires <= ?;", (time.time(),)).rowcount



def kv_update(store: Store, key: str, fn: Callable[[Any], Any], ttl: Optional[float] = None, attempts: int = 50) -> Any:
    """JSON read-modify-write of one key: new = fn(current object or None); stored via cas_row, retried when another
    writer got in between. `ttl` applies when the key is created (an update keeps the key's expiry). Returns new.
    If fn returns None nothing is written and None is returned (fn still gets None for a missing key)."""
    for _ in range(attempts):
        cur = store.get(key)
        new = fn(json.loads(cur) if cur is not None else None)
        if new is None:
            return None
        blob = json.dumps(new)
        if (store.set(key, blob, nx=True, ttl=ttl) if cur is None else store.cas_row(key, cur, blob)):
            return new
    raise RuntimeError(f"kv_update {key!r}: still contended after {attempts} attempts")
