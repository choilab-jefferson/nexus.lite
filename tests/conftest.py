import os
import sys
import tempfile

import pytest


def pytest_configure(config):
    """macOS: pytest's default temp root (/private/var/folders/.../pytest-of-USER/) is so long that unix sockets the
    tests create under tmp_path exceed sun_path (104 bytes) and fail with "socket path too long". Linux CI has short
    paths. Without an explicit --basetemp, use a fresh short root under /tmp on macOS (one per run, so parallel runs
    never share it)."""
    if sys.platform == "darwin" and not config.option.basetemp:
        config.option.basetemp = tempfile.mkdtemp(prefix="nxl-", dir="/tmp")

_GUARD_ENV = (
    "NEXUS_DELEGATED_ROLE",
    "NEXUS_DELEGATION_DEPTH",
    "NEXUS_MAX_DELEGATION_DEPTH",
    "NEXUS_SENSITIVITY",
    "NEXUS_ARTIFACTS_DIR",
    "NEXUS_BUS_DIR",
    "NEXUS_BUS_RUN_DIR",
    "NEXUS_LITE_MEM_MAX",
    "NEXUS_LITE_MEM_ENFORCER",
    "NEXUS_LITE_MEM_POLL",
    "XRUN_MEM_ENFORCER",
    "XRUN_MEM_POLL",
    "XRUN_ROOTS_INDEX",
    "RUN_DIR",
)


@pytest.fixture(autouse=True)
def _hermetic_nexus_env(monkeypatch, tmp_path_factory):
    """Keep the suite independent of an enclosing nexus worker shell (and keep `job start` out of the real roots index)."""
    for name in _GUARD_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NEXUS_LITE_ROOTS_INDEX", str(tmp_path_factory.mktemp("rootsidx") / "roots"))


@pytest.fixture(autouse=True)
def _isolated_store(tmp_path_factory, monkeypatch):
    """Default isolation for EVERY test: workspace, sockets and STM point at tmp_path, so no test can write tasks
    into the live nexus-lite store of the project the suite runs in. monkeypatch restores whatever nl.init() sets."""
    root = tmp_path_factory.mktemp("lite")  # not tmp_path: tests list/assert on their own tmp_path contents
    ws = root / "ws"
    socks = root / "s"
    ws.mkdir()
    socks.mkdir()
    monkeypatch.setenv("NEXUS_LITE_HOME", str(ws))
    monkeypatch.setenv("NEXUS_LITE_DIR", str(ws))  # _db.get_workspace prefers it over HOME
    monkeypatch.delenv("NEXUS_STM_DIR", raising=False)
    # An agent shell pins NEXUS_PROJECT_ID to the host project. stm.get_stm_root() then finds that project under
    # ~/.local/share/nexus/stm and writes demo/test tasks into the REAL flow. Without it the id is
    # derived from the tmp workspace, which has no system STM, so everything stays under <ws>/stm.
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    monkeypatch.setenv("NEXUS_LITE_SOCK_DIR", str(socks))


@pytest.fixture(autouse=True)
def _close_db_connections():
    """_db.connect() caches one connection per (thread, db path); close them so none outlives its tmp workspace."""
    yield
    from nexus_lite import _db

    _db._close_all()


@pytest.fixture(autouse=True)
def _loom_fake_env_forwarded(monkeypatch):
    """The fake loom binaries in the tests are driven by LOOM_FAKE_* vars; loom_env otherwise forwards only the
    LOOM_* names the real loom reads, so let these through."""
    try:
        from nexus_lite import loom
    except Exception:
        return

    class _Cfg(frozenset):
        def __contains__(self, k):
            return frozenset.__contains__(self, k) or str(k).startswith("LOOM_FAKE_")
    monkeypatch.setattr(loom, "_LOOM_CONFIG", _Cfg(loom._LOOM_CONFIG))
