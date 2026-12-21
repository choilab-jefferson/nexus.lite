"""Tests for git linked worktree project-id convergence in `nexus_lite.memory.stm`."""

from __future__ import annotations

import errno
import logging
import os
import subprocess
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from nexus_lite import _db
from nexus_lite.memory import stm


def _git(cwd: Path, *args: str) -> str:
    env = dict(
        os.environ,
        GIT_AUTHOR_NAME="t",
        GIT_AUTHOR_EMAIL="t@t",
        GIT_COMMITTER_NAME="t",
        GIT_COMMITTER_EMAIL="t@t",
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
    )
    res = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True, env=env)
    return res.stdout.strip()


def _init_repo(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    (path / "README.md").write_text("hi\n", encoding="utf-8")
    _git(path, "add", "README.md")
    _git(path, "commit", "-q", "-m", "init")
    return path


def test_primary_mints_then_linked_worktree_shares_exact_pid(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt_sib = tmp_path / "wt-sib"
    wt_nested = main / "nested-wt" / "wt-nested"
    _git(main, "worktree", "add", "-q", str(wt_sib), "-b", "feat-sib")
    _git(main, "worktree", "add", "-q", str(wt_nested), "-b", "feat-nested")

    pid = stm.resolve_project_id(main, persist=True)
    assert stm.is_valid_id(pid, "p")

    for p in (wt_sib, wt_sib / "sub", wt_nested):
        p.mkdir(parents=True, exist_ok=True)
        assert stm.resolve_project_id(p, persist=True) == pid
        assert not (p / ".nexus" / "project-id").exists()
    assert not (wt_sib / ".nexus").exists()
    assert not (wt_nested / ".nexus").exists()


def test_manual_worktree_gitdir_and_commondir_shares_primary_pid(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = tmp_path / "main"
    gd = main / ".git" / "worktrees" / "wt1"
    gd.mkdir(parents=True)
    (gd / "commondir").write_text("../..\n", encoding="utf-8")

    wt = tmp_path / "wt-manual"
    wt.mkdir()
    (wt / ".git").write_text(f"gitdir: {gd}\n", encoding="utf-8")

    pid = stm.resolve_project_id(main, persist=True)
    assert stm.resolve_project_id(wt, persist=True) == pid
    assert not (wt / ".nexus").exists()

    # Symlink to linked worktree + relative gitdir also resolve to primary
    wt_rel = tmp_path / "wt-rel"
    gd_rel = main / ".git" / "worktrees" / "wt-rel"
    gd_rel.mkdir(parents=True)
    (gd_rel / "commondir").write_text("../..\n", encoding="utf-8")
    wt_rel.mkdir()
    (wt_rel / ".git").write_text("gitdir: ../main/.git/worktrees/wt-rel\n", encoding="utf-8")
    wt_link = tmp_path / "wt-link"
    wt_link.symlink_to(wt_rel)

    assert stm.resolve_project_id(wt_rel, persist=True) == pid
    assert stm.resolve_project_id(wt_link, persist=True) == pid
    assert not (wt_rel / ".nexus").exists()


def test_linked_worktree_first_mints_at_primary_root_with_gitignore(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-first"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-first")
    wt_sub = wt / "pkg" / "sub"
    wt_sub.mkdir(parents=True)

    pid = stm.resolve_project_id(wt_sub, persist=True)
    assert stm.is_valid_id(pid, "p")

    assert (main / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == pid
    assert (main / ".nexus" / ".gitignore").read_text(encoding="utf-8") == _db.DOT_NEXUS_GITIGNORE
    assert not (wt / ".nexus").exists()
    assert not (wt_sub / ".nexus").exists()
    assert stm.resolve_project_id(main, persist=False) == pid
    assert stm.resolve_project_id(wt, persist=False) == pid

    # Deploy files at primary root stay tracked/unignored while project-id is ignored
    (main / ".nexus" / "deploy").write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    (main / ".nexus" / "deploy.d").mkdir(exist_ok=True)
    (main / ".nexus" / "deploy.d" / "step.sh").write_text("echo step\n", encoding="utf-8")
    status = _git(main, "status", "--porcelain", "--untracked-files=all")
    assert ".nexus/.gitignore" in status
    assert ".nexus/deploy" in status
    assert ".nexus/deploy.d/step.sh" in status
    assert ".nexus/project-id" not in status


def test_worktree_precedence_dot_nexus_over_legacy_and_legacy_shared(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-legacy"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-legacy")

    # 1. Legacy <common_dir>/nexus/project-id resolves identically in primary & worktree
    p_git = stm.mint_id("p")
    (main / ".git" / "nexus").mkdir(parents=True)
    (main / ".git" / "nexus" / "project-id").write_text(p_git + "\n", encoding="utf-8")
    (main / ".nexus_project_id").write_text(stm.mint_id("p") + "\n", encoding="utf-8")

    assert stm.resolve_project_id(main, persist=True) == p_git
    assert stm.resolve_project_id(wt, persist=True) == p_git
    assert not (main / ".nexus" / "project-id").exists()
    assert not (wt / ".nexus").exists()

    # 2. <primary_root>/.nexus/project-id overrides legacy <common_dir>/nexus/project-id
    p_primary = stm.mint_id("p")
    (main / ".nexus").mkdir(parents=True)
    (main / ".nexus" / "project-id").write_text(p_primary + "\n", encoding="utf-8")
    assert stm.resolve_project_id(wt, persist=False) == p_primary
    assert stm.resolve_project_id(main, persist=False) == p_primary

    # 3. <primary_root>/.nexus_project_id resolves identically when no higher source exists
    main2 = _init_repo(tmp_path / "main2")
    wt2 = tmp_path / "wt2"
    _git(main2, "worktree", "add", "-q", str(wt2), "-b", "feat-dot")
    p_dot = stm.mint_id("p")
    (main2 / ".nexus_project_id").write_text(p_dot + "\n", encoding="utf-8")
    assert stm.resolve_project_id(wt2, persist=True) == p_dot
    assert stm.resolve_project_id(main2, persist=True) == p_dot
    assert not (main2 / ".nexus" / "project-id").exists()


def test_submodule_and_nested_child_repo_not_shadowed_by_ancestor(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    sub_src = _init_repo(tmp_path / "sub_src")
    parent = _init_repo(tmp_path / "parent")
    (parent / ".nexus").mkdir()
    p_parent = stm.mint_id("p")
    (parent / ".nexus" / "project-id").write_text(p_parent + "\n", encoding="utf-8")

    _git(parent, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_src), "sub")
    sub = parent / "sub"

    # Submodule common_dir basename is not .git -> submodule is its own root, not linked to parent
    p_sub_legacy = stm.mint_id("p")
    sub_gd = parent / ".git" / "modules" / "sub"
    (sub_gd / "nexus").mkdir(parents=True)
    (sub_gd / "nexus" / "project-id").write_text(p_sub_legacy + "\n", encoding="utf-8")
    assert stm.resolve_project_id(sub, persist=False) == p_sub_legacy

    # Without legacy id, submodule mints its own .nexus/project-id (not parent's)
    (sub_gd / "nexus" / "project-id").unlink()
    p_sub = stm.resolve_project_id(sub, persist=True)
    assert p_sub != p_parent
    assert (sub / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_sub

    # A linked worktree of that submodule resolves to the submodule root's .nexus/project-id
    sub_wt = tmp_path / "sub_wt"
    _git(sub, "worktree", "add", "-q", str(sub_wt), "-b", "feat-sub-wt")
    assert stm.resolve_project_id(sub_wt, persist=True) == p_sub
    assert not (sub_wt / ".nexus").exists()

    # Nested child repo with legacy .nexus_project_id beats ancestor .nexus/project-id
    child_repo = _init_repo(parent / "child-repo")
    p_child_dot = stm.mint_id("p")
    (child_repo / ".nexus_project_id").write_text(p_child_dot + "\n", encoding="utf-8")
    assert stm.resolve_project_id(child_repo, persist=False) == p_child_dot


def test_invalid_primary_project_id_not_overwritten_from_worktree(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-invalid"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-invalid")

    (main / ".nexus").mkdir()
    pid_file = main / ".nexus" / "project-id"
    pid_file.write_text("not-a-valid-pid\n", encoding="utf-8")

    p1 = stm.resolve_project_id(wt, persist=True)
    p2 = stm.resolve_project_id(main, persist=True)
    assert stm.is_valid_id(p1, "p")
    assert p1 == p2
    assert pid_file.read_text(encoding="utf-8") == "not-a-valid-pid\n"
    assert not (wt / ".nexus").exists()

    # Also verify flock fallback refuses to overwrite an existing invalid file
    def _no_link(src, dst):
        raise OSError(errno.ENOTSUP, "hardlinks not supported")

    monkeypatch.setattr(os, "link", _no_link)
    with pytest.raises(FileExistsError):
        stm._persist_project_id_exclusive(pid_file, stm.mint_id("p"))
    assert pid_file.read_text(encoding="utf-8") == "not-a-valid-pid\n"


def test_concurrent_race_between_primary_and_worktree_first_writer_wins(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-race"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-race")

    n_threads = 12
    barrier = threading.Barrier(n_threads)

    def _worker(idx: int) -> str:
        barrier.wait()
        return stm.resolve_project_id(wt if idx % 2 == 0 else main, persist=True)

    with ThreadPoolExecutor(max_workers=n_threads) as pool:
        results = list(pool.map(_worker, range(n_threads)))

    on_disk = (main / ".nexus" / "project-id").read_text(encoding="utf-8").strip()
    assert stm.is_valid_id(on_disk, "p")
    assert set(results) == {on_disk}
    assert not (wt / ".nexus").exists()


def test_readonly_primary_caches_consistently_for_worktree(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("chmod 0555 does not restrict root")

    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-ro"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-ro")

    os.chmod(main, 0o555)
    try:
        p_wt = stm.resolve_project_id(wt, persist=True)
        p_main = stm.resolve_project_id(main, persist=True)
        assert stm.is_valid_id(p_wt, "p")
        assert p_wt == p_main
        assert not (wt / ".nexus").exists()
    finally:
        os.chmod(main, 0o755)


def test_subdir_own_id_promoted_to_primary(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-promo"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-promo")

    sub = main / "pkg" / "sub"
    (sub / ".nexus").mkdir(parents=True)
    p_sub = stm.mint_id("p")
    sub_pid_file = sub / ".nexus" / "project-id"
    sub_pid_file.write_text(p_sub + "\n", encoding="utf-8")

    # persist=False returns promoted id without writing to primary
    assert stm.resolve_project_id(sub, persist=False) == p_sub
    assert not (main / ".nexus" / "project-id").exists()

    # persist=True promotes to <primary>/.nexus/project-id and leaves subdir untouched
    assert stm.resolve_project_id(sub, persist=True) == p_sub
    assert (main / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_sub
    assert (main / ".nexus" / ".gitignore").read_text(encoding="utf-8") == _db.DOT_NEXUS_GITIGNORE
    assert sub_pid_file.read_text(encoding="utf-8").strip() == p_sub

    # Both primary and linked worktree read the promoted id
    assert stm.resolve_project_id(main, persist=False) == p_sub
    assert stm.resolve_project_id(wt, persist=False) == p_sub


def test_worktree_own_dot_nexus_project_id_promote_ignore_and_invalid_subdir(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)

    # 1. Linked worktree-own .nexus_project_id is promoted when primary is empty
    main1 = _init_repo(tmp_path / "main1")
    wt1 = tmp_path / "wt1"
    _git(main1, "worktree", "add", "-q", str(wt1), "-b", "feat-wt-dot")
    p_wt_dot = stm.mint_id("p")
    (wt1 / ".nexus_project_id").write_text(p_wt_dot + "\n", encoding="utf-8")

    assert stm.resolve_project_id(wt1, persist=True) == p_wt_dot
    assert (main1 / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_wt_dot
    assert (wt1 / ".nexus_project_id").read_text(encoding="utf-8").strip() == p_wt_dot
    assert stm.resolve_project_id(main1, persist=False) == p_wt_dot

    # 2. Linked worktree-own .nexus_project_id is ignored when primary already has an id
    main2 = _init_repo(tmp_path / "main2")
    wt2 = tmp_path / "wt2"
    _git(main2, "worktree", "add", "-q", str(wt2), "-b", "feat-wt-ignored")
    p_prim = stm.mint_id("p")
    (main2 / ".nexus").mkdir()
    (main2 / ".nexus" / "project-id").write_text(p_prim + "\n", encoding="utf-8")
    p_wt_other = stm.mint_id("p")
    (wt2 / ".nexus_project_id").write_text(p_wt_other + "\n", encoding="utf-8")

    assert stm.resolve_project_id(wt2, persist=True) == p_prim
    assert (wt2 / ".nexus_project_id").read_text(encoding="utf-8").strip() == p_wt_other

    # 3. Invalid subdir file never blocks primary minting
    main3 = _init_repo(tmp_path / "main3")
    sub3 = main3 / "sub"
    (sub3 / ".nexus").mkdir(parents=True)
    bad_file = sub3 / ".nexus" / "project-id"
    bad_file.write_text("not-a-valid-pid\n", encoding="utf-8")

    minted = stm.resolve_project_id(sub3, persist=True)
    assert stm.is_valid_id(minted, "p")
    assert (main3 / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == minted
    assert bad_file.read_text(encoding="utf-8") == "not-a-valid-pid\n"


def test_primary_wins_over_differing_subdir_and_logs_once(tmp_path, monkeypatch, caplog):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    (main / ".nexus").mkdir()
    p_prim = stm.mint_id("p")
    (main / ".nexus" / "project-id").write_text(p_prim + "\n", encoding="utf-8")

    sub = main / "nested" / "sub"
    (sub / ".nexus").mkdir(parents=True)
    p_sub = stm.mint_id("p")
    sub_file = sub / ".nexus" / "project-id"
    sub_file.write_text(p_sub + "\n", encoding="utf-8")

    with caplog.at_level(logging.WARNING, logger=stm.__name__):
        assert stm.resolve_project_id(sub, persist=True) == p_prim
        assert stm.resolve_project_id(sub, persist=True) == p_prim
        assert stm.resolve_project_id(sub, persist=False) == p_prim

    assert sub_file.read_text(encoding="utf-8").strip() == p_sub
    hits = [r for r in caplog.records if p_sub in r.getMessage() and str(sub_file) in r.getMessage()]
    assert len(hits) == 1


def test_two_differing_subdir_ids_mint_fresh_primary(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    sub_a = main / "a"
    sub_b = sub_a / "b"
    (sub_a / ".nexus").mkdir(parents=True)
    (sub_b / ".nexus").mkdir(parents=True)

    p_a = stm.mint_id("p")
    p_b = stm.mint_id("p")
    (sub_a / ".nexus" / "project-id").write_text(p_a + "\n", encoding="utf-8")
    (sub_b / ".nexus" / "project-id").write_text(p_b + "\n", encoding="utf-8")

    pid = stm.resolve_project_id(sub_b, persist=True)
    assert stm.is_valid_id(pid, "p")
    assert pid not in (p_a, p_b)
    assert (main / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == pid
    assert (sub_a / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_a
    assert (sub_b / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_b


def test_dot_nexus_dir_inside_git_repo_resolves_as_parent(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")
    wt = tmp_path / "wt-dotnexus"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "feat-dotnexus")

    p_prim = stm.mint_id("p")
    (main / ".nexus").mkdir()
    (main / ".nexus" / "project-id").write_text(p_prim + "\n", encoding="utf-8")

    assert stm.resolve_project_id(main / ".nexus", persist=True) == p_prim
    assert not (main / ".nexus" / ".nexus").exists()

    assert stm.resolve_project_id(wt / ".nexus", persist=True) == p_prim
    assert not (wt / ".nexus").exists()

    # Subdir .nexus passed directly promotes when primary is empty
    main2 = _init_repo(tmp_path / "main2")
    sub_nexus = main2 / "sub" / ".nexus"
    sub_nexus.mkdir(parents=True)
    p_sub = stm.mint_id("p")
    (sub_nexus / "project-id").write_text(p_sub + "\n", encoding="utf-8")

    assert stm.resolve_project_id(sub_nexus, persist=True) == p_sub
    assert (main2 / ".nexus" / "project-id").read_text(encoding="utf-8").strip() == p_sub
    assert not (sub_nexus / ".nexus").exists()


def test_project_id_lock_used_on_os_link_path(tmp_path, monkeypatch):
    monkeypatch.delenv("NEXUS_PROJECT_ID", raising=False)
    main = _init_repo(tmp_path / "main")

    link_calls: list[tuple[str, str]] = []
    orig_link = os.link

    def _spy_link(src, dst):
        link_calls.append((str(src), str(dst)))
        return orig_link(src, dst)

    monkeypatch.setattr(os, "link", _spy_link)

    flock_ops: list[int] = []
    if stm._fcntl is not None:
        orig_flock = stm._fcntl.flock

        def _spy_flock(fd, op):
            flock_ops.append(op)
            return orig_flock(fd, op)

        monkeypatch.setattr(stm._fcntl, "flock", _spy_flock)

    pid = stm.resolve_project_id(main, persist=True)
    assert stm.is_valid_id(pid, "p")
    assert len(link_calls) == 1
    assert (main / ".nexus" / ".project-id.lock").exists()
    if stm._fcntl is not None:
        assert stm._fcntl.LOCK_EX in flock_ops
        assert stm._fcntl.LOCK_UN in flock_ops
