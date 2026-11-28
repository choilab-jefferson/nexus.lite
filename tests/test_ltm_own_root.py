"""LTM with its own root (NEXUS_LITE_LTM_DIR): pages and index stay out of the bus workspace and its lite.db."""
import sqlite3

from nexus_lite.memory import ltm


def test_own_root_keeps_pages_and_index_apart_from_the_workspace(tmp_path, monkeypatch):
    ws, mem = tmp_path / "ws", tmp_path / "mem_a"
    monkeypatch.setenv("NEXUS_LITE_DIR", str(ws))
    monkeypatch.setenv(ltm.LTM_DIR_ENV, str(mem))
    p = ltm.wiki_write("lessons/e001", "calibrate before pooling")
    assert p == (mem / "wiki" / "lessons" / "e001.md").resolve()
    assert ltm.wiki_read("lessons/e001") == "calibrate before pooling"
    assert [r["slug"] for r in ltm.wiki_search("calibrate")] == ["lessons/e001"]
    assert [d["slug"] for d in ltm.wiki_list()] == ["lessons/e001"]
    assert (mem / "ltm.db").is_file() and not (ws / "wiki").exists()
    lite_db = ws / "lite.db"
    if lite_db.exists():   # the workspace index never holds the page
        con = sqlite3.connect(str(lite_db))
        try:
            rows = con.execute("SELECT count(*) FROM wiki_fts").fetchone()[0]
        except sqlite3.OperationalError:
            rows = 0
        assert rows == 0


def test_two_roots_do_not_see_each_other(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "ws"))
    monkeypatch.setenv(ltm.LTM_DIR_ENV, str(tmp_path / "a"))
    ltm.wiki_write("note", "alpha secret")
    monkeypatch.setenv(ltm.LTM_DIR_ENV, str(tmp_path / "b"))
    assert ltm.wiki_search("alpha") == [] and ltm.wiki_list() == []


def test_without_the_env_the_workspace_wiki_is_used(tmp_path, monkeypatch):
    monkeypatch.setenv("NEXUS_LITE_DIR", str(tmp_path / "ws"))
    monkeypatch.delenv(ltm.LTM_DIR_ENV, raising=False)
    ltm.wiki_write("x", "hello")
    assert (tmp_path / "ws" / "wiki" / "x.md").is_file() and ltm.wiki_search("hello")[0]["slug"] == "x"
