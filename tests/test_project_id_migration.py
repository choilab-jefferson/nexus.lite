"""Tests for project-id resolver migration (`nexus_lite/memory/stm.py` & `_db.py`)."""

from __future__ import annotations

import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nexus_lite import _db
from nexus_lite.memory import stm


def test_precedence_env_over_all(tmp_path, monkeypatch):
    ws = tmp_path / "proj"
    ws.mkdir()
    (ws / ".nexus").mkdir()
    p_dot_nexus = stm.mint_id("p")
    (ws / ".nexus" / "project-id").write_text(p_dot_nexus + "\n", encoding="utf-8")
    (ws / ".git" / "nexus").mkdir(parents=True)
    (ws / ".git" / "nexus" / "project-id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")
    (ws / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")

    p_env = stm.mint_id("p")
    monkeypatch.setenv("NEXUS_PROJECT_ID", p_env)
    assert stm.resolve_project_id(ws) == p_env

    # Invalid env falls through to .nexus/project-id
    monkeypatch.setenv("NEXUS_PROJECT_ID", "invalid-id")
    assert stm.resolve_project_id(ws) == p_dot_nexus


def test_precedence_dot_nexus_over_legacy_and_parent_legacy(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    parent = tmp_path / "parent"
    parent.mkdir()
    (parent / ".git" / "nexus").mkdir(parents=True)
    p_parent_git = stm.mint_id("p")
    (parent / ".git" / "nexus" / "project-id").write_text(p_parent_git + "\n", encoding="utf-8")
    (parent / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")

    child = parent / "sub" / "child"
    child.mkdir(parents=True)
    (child / ".nexus").mkdir()
    p_child_nexus = stm.mint_id("p")
    (child / ".nexus" / "project-id").write_text(p_child_nexus + "\n", encoding="utf-8")

    # Non-git subdir's .nexus/project-id loses to enclosing git parent's primary id
    assert stm.resolve_project_id(child) == p_parent_git

    # Nested git child repo beats parent; same-dir .nexus/project-id beats .git/nexus/project-id and .nexus_project_id
    (child / ".git" / "nexus").mkdir(parents=True)
    (child / ".git" / "nexus" / "project-id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")
    (child / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")
    assert stm.resolve_project_id(child) == p_child_nexus

    # Non-git parent still allows child .nexus/project-id to win
    ng_parent = tmp_path / "nongit_parent"
    ng_parent.mkdir()
    (ng_parent / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")
    ng_child = ng_parent / "sub" / "child"
    (ng_child / ".nexus").mkdir(parents=True)
    p_ng_child = stm.mint_id("p")
    (ng_child / ".nexus" / "project-id").write_text(p_ng_child + "\n", encoding="utf-8")
    assert stm.resolve_project_id(ng_child) == p_ng_child


def test_child_legacy_beats_ancestor_dot_nexus_project_id(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    parent = tmp_path / "home_like"
    (parent / ".nexus").mkdir(parents=True)
    p_parent = stm.mint_id("p")
    (parent / ".nexus" / "project-id").write_text(p_parent + "\n", encoding="utf-8")

    # (a) Parent .nexus/project-id + child .git/nexus/project-id -> child's legacy id
    child_git = parent / "repo_git"
    (child_git / ".git" / "nexus").mkdir(parents=True)
    p_child_git = stm.mint_id("p")
    (child_git / ".git" / "nexus" / "project-id").write_text(p_child_git + "\n", encoding="utf-8")
    assert stm.resolve_project_id(child_git, persist=False) == p_child_git
    sub_git = child_git / "pkg" / "sub"
    sub_git.mkdir(parents=True)
    assert stm.resolve_project_id(sub_git, persist=False) == p_child_git

    # (b) Parent .nexus/project-id + child .nexus_project_id -> child's legacy id
    child_marker = parent / "repo_marker"
    child_marker.mkdir()
    p_child_marker = stm.mint_id("p")
    (child_marker / ".nexus_project_id").write_text(p_child_marker + "\n", encoding="utf-8")
    assert stm.resolve_project_id(child_marker, persist=False) == p_child_marker
    sub_marker = child_marker / "pkg"
    sub_marker.mkdir()
    assert stm.resolve_project_id(sub_marker, persist=False) == p_child_marker


def test_persist_project_id_no_hardlink_flock_fallback(tmp_path, monkeypatch):
    import errno

    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    ws = tmp_path / "no_link_proj"
    ws.mkdir()

    def _no_link(src, dst):
        raise OSError(errno.ENOTSUP, "hardlinks not supported")

    monkeypatch.setattr(os, "link", _no_link)

    n_threads = 8
    barrier = threading.Barrier(n_threads)

    def _worker(_idx: int) -> str:
        barrier.wait()
        return stm.resolve_project_id(ws, persist=True)

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        results = list(pool.map(_worker, range(n_threads)))

    on_disk = (ws / ".nexus" / "project-id").read_text(encoding="utf-8").strip()
    assert stm.is_valid_id(on_disk, "p")
    assert set(results) == {on_disk}
    assert (ws / ".nexus" / ".project-id.lock").exists()


def test_legacy_fallbacks_read_only(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    # 1. .git/nexus/project-id beats .nexus_project_id
    ws = tmp_path / "repo"
    (ws / ".git" / "nexus").mkdir(parents=True)
    p_git = stm.mint_id("p")
    (ws / ".git" / "nexus" / "project-id").write_text(p_git + "\n", encoding="utf-8")
    (ws / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")
    assert stm.resolve_project_id(ws, persist=True) == p_git
    assert not (ws / ".nexus" / "project-id").exists()

    # 2. gitdir: worktree/submodule resolution
    wt_root = tmp_path / "wt_main"
    (wt_root / ".git" / "worktrees" / "wt1").mkdir(parents=True)
    (wt_root / ".git" / "nexus").mkdir(parents=True)
    p_wt = stm.mint_id("p")
    (wt_root / ".git" / "nexus" / "project-id").write_text(p_wt + "\n", encoding="utf-8")

    wt = tmp_path / "wt1"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {wt_root / '.git' / 'worktrees' / 'wt1'}\n", encoding="utf-8")
    assert stm.resolve_project_id(wt, persist=True) == p_wt

    # 3. .nexus_project_id fallback when no .nexus/project-id or .git/nexus/project-id
    ws_old = tmp_path / "legacy_marker"
    ws_old.mkdir()
    p_marker = stm.mint_id("p")
    (ws_old / ".nexus_project_id").write_text(p_marker + "\n", encoding="utf-8")
    assert stm.resolve_project_id(ws_old, persist=True) == p_marker


def test_fresh_projects_mint_distinct_random_ids_and_persist(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    ws1 = tmp_path / "proj_a"
    ws2 = tmp_path / "proj_b"
    ws1.mkdir()
    ws2.mkdir()
    # Even if .git exists, new lite projects must NOT write .git/nexus/project-id or root .nexus_project_id
    (ws1 / ".git").mkdir()

    pid1 = stm.resolve_project_id(ws1, persist=True)
    pid2 = stm.resolve_project_id(ws2, persist=True)

    assert stm.is_valid_id(pid1, "p")
    assert stm.is_valid_id(pid2, "p")
    assert pid1 != pid2
    assert pid1 != stm.derive_id("p", "project", str(ws1.resolve()))
    assert pid2 != stm.derive_id("p", "project", str(ws2.resolve()))

    # Persisted to .nexus/project-id + .nexus/.gitignore
    assert (ws1 / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == pid1
    assert (ws2 / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == pid2
    assert (ws1 / ".nexus" / ".gitignore").read_text(encoding="utf-8") == _db.DOT_NEXUS_GITIGNORE
    assert (ws2 / ".nexus" / ".gitignore").read_text(encoding="utf-8") == _db.DOT_NEXUS_GITIGNORE

    # Legacy files were NOT written
    assert not (ws1 / ".nexus_project_id").exists()
    assert not (ws2 / ".nexus_project_id").exists()
    assert not (ws1 / ".git" / "nexus" / "project-id").exists()

    # Repeated calls return the exact persisted id
    assert stm.resolve_project_id(ws1, persist=True) == pid1
    assert stm.resolve_project_id(ws1, persist=False) == pid1
    assert stm.resolve_project_id(ws2, persist=False) == pid2


def test_persist_false_does_not_write(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    ws = tmp_path / "uninit"
    ws.mkdir()
    pid = stm.resolve_project_id(ws, persist=False)
    assert stm.is_valid_id(pid, "p")
    assert not (ws / ".nexus").exists()
    assert not (ws / ".nexus_project_id").exists()


def test_db_init_writes_project_id_and_gitignore_inside_dot_nexus(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    monkeypatch.delenv("NEXUS_LITE_DIR", raising=False)
    monkeypatch.delenv("NEXUS_LITE_HOME", raising=False)
    monkeypatch.chdir(tmp_path)
    _db.reset_init()

    ws = _db.init()
    assert ws == (tmp_path / ".nexus").resolve()
    assert (ws / ".gitignore").read_text(encoding="utf-8") == _db.DOT_NEXUS_GITIGNORE
    assert (ws / "project-id").is_file()
    assert not (ws / ".nexus").exists()
    assert not (tmp_path / ".nexus_project_id").exists()
    pid = stm.resolve_project_id(tmp_path, persist=False)
    assert pid == (ws / "project-id").read_text(encoding="utf-8").strip()


def test_derive_id_and_node_id_helpers_preserved():
    t1 = stm.node_id_for_task("task-alpha")
    t2 = stm.node_id_for_task("task-alpha")
    assert stm.is_valid_id(t1, "t") and t1 == t2

    s1 = stm.node_id_for_session("sess-main")
    s2 = stm.node_id_for_session("sess-main")
    assert stm.is_valid_id(s1, "s") and s1 == s2


def test_concurrent_resolve_project_id_first_writer_wins(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    ws = tmp_path / "concurrent_proj"
    ws.mkdir()

    n_threads = 16
    barrier = threading.Barrier(n_threads)

    def _worker(_idx: int) -> str:
        barrier.wait()
        return stm.resolve_project_id(ws, persist=True)

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        results = list(pool.map(_worker, range(n_threads)))

    on_disk = (ws / ".nexus" / "project-id").read_text(encoding="utf-8").strip()
    assert stm.is_valid_id(on_disk, "p")
    assert set(results) == {on_disk}


def test_readonly_dir_caches_project_id_in_process(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("chmod 0555 does not restrict root")
    ws = tmp_path / "ro_proj"
    ws.mkdir()
    os.chmod(ws, 0o555)
    try:
        pid1 = stm.resolve_project_id(ws, persist=True)
        pid2 = stm.resolve_project_id(ws, persist=True)
        pid3 = stm.resolve_project_id(ws, persist=False)
        assert stm.is_valid_id(pid1, "p")
        assert pid1 == pid2 == pid3
        assert not (ws / ".nexus").exists()
    finally:
        os.chmod(ws, 0o755)


def test_gitignore_allows_deploy_files_and_preserves_existing(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    monkeypatch.delenv("NEXUS_LITE_DIR", raising=False)
    monkeypatch.delenv("NEXUS_LITE_HOME", raising=False)
    _db.reset_init()

    repo = tmp_path / "git_proj"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)

    pid = stm.resolve_project_id(repo, persist=True)
    assert stm.is_valid_id(pid, "p")
    _db.init(repo / ".nexus")

    deploy = repo / ".nexus" / "deploy"
    deploy.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    hook = repo / ".nexus" / "deploy.d" / "hook.sh"
    hook.parent.mkdir(parents=True, exist_ok=True)
    hook.write_text("#!/bin/sh\necho hook\n", encoding="utf-8")
    (repo / ".nexus" / "lite.db").touch()

    def _is_ignored(rel: str) -> bool:
        return subprocess.run(["git", "check-ignore", "-q", rel], cwd=repo).returncode == 0

    assert not _is_ignored(".nexus/.gitignore")
    assert not _is_ignored(".nexus/deploy")
    assert not _is_ignored(".nexus/deploy.d/hook.sh")
    assert _is_ignored(".nexus/project-id")
    assert _is_ignored(".nexus/lite.db")

    # Existing .nexus/.gitignore must never be overwritten
    custom = tmp_path / "custom_gi_proj"
    (custom / ".nexus").mkdir(parents=True)
    (custom / ".nexus" / ".gitignore").write_text("custom-pattern\n", encoding="utf-8")
    stm.resolve_project_id(custom, persist=True)
    _db.reset_init()
    _db.init(custom / ".nexus")
    assert (custom / ".nexus" / ".gitignore").read_text(encoding="utf-8") == "custom-pattern\n"
