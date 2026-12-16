import os
import sqlite3
import time
from unittest.mock import patch

import numpy as np
import pytest

from gitscribe.core.indexer import index_store, merkle

CFG = {"embedding": {"provider": "local", "model": "test"}}
OLD = time.time() - 3600  # outside the racy window, so stat caching applies


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(index_store, "INDEX_DB_PATH", tmp_path / "index.db")
    r = tmp_path / "repo"
    (r / "pkg").mkdir(parents=True)
    monkeypatch.chdir(r)
    return r


def write(path, text):
    path.write_text(text)
    os.utime(path, (OLD, OLD))


def run(repo, force=False):
    with patch.object(index_store, "embed_symbols", side_effect=lambda s, c: [np.zeros(4) for _ in s]):
        return index_store.reindex(str(repo), CFG, force=force)


def edges(name):
    conn = index_store._get_connection()
    try:
        return [tuple(r) for r in conn.execute(
            "SELECT target_id IS NOT NULL, confidence FROM edges WHERE target_name = ?", (name,))]
    finally:
        conn.close()


def test_scoped_resolution_across_files(repo):
    write(repo / "pkg" / "__init__.py", "")
    write(repo / "pkg" / "base.py", "class Base:\n    def run(self):\n        return self.step()\n    def step(self):\n        return 1\n")
    write(repo / "pkg" / "child.py", "from pkg.base import Base\nclass Child(Base):\n    def go(self):\n        return self.run()\n")
    run(repo)
    assert edges("run") == [(1, "exact")]  # inherited method found through the import-resolved base
    assert edges("Base") == [(1, "import")]


def test_file_deps_and_cycles(repo):
    write(repo / "pkg" / "__init__.py", "")
    write(repo / "pkg" / "a.py", "from pkg import b\n")
    write(repo / "pkg" / "b.py", "from pkg import a\n")
    run(repo)
    deps = index_store.file_dependencies("pkg/a.py")
    assert [os.path.basename(d.file) for d in deps] == ["b.py"]
    assert len(index_store.import_cycles()) == 1


def test_unchanged_run_reads_no_files(repo):
    write(repo / "a.py", "def f():\n    pass\n")
    run(repo)
    with patch.object(merkle, "leaf_hash", side_effect=AssertionError("file was re-read")):
        assert run(repo).skipped_entirely


def test_new_duplicate_name_unresolves_stale_heuristic_edge(repo):
    write(repo / "a.py", "def caller():\n    return unique_fn()\n")
    write(repo / "c.py", "def unique_fn():\n    return 1\n")
    run(repo)
    assert edges("unique_fn") == [(1, "heuristic")]
    write(repo / "d.py", "def unique_fn():\n    return 2\n")
    run(repo)
    assert edges("unique_fn") == [(0, None)]
    (repo / "d.py").unlink()
    run(repo)
    assert edges("unique_fn") == [(1, "heuristic")]


def test_failed_run_leaves_previous_index_and_is_retried(repo):
    write(repo / "a.py", "def f():\n    pass\n")
    run(repo)
    write(repo / "a.py", "def f():\n    pass\ndef g():\n    pass\n")
    with patch.object(index_store, "_rebuild_file_deps", side_effect=RuntimeError("boom")):
        with pytest.raises(RuntimeError):
            run(repo)
    conn = sqlite3.connect(index_store.INDEX_DB_PATH)
    assert conn.execute("SELECT COUNT(*) FROM symbols WHERE name = 'g'").fetchone()[0] == 0
    conn.close()
    assert run(repo).files_changed == 1


def test_pre_v3_index_is_cleared_and_rebuilt(repo):
    write(repo / "a.py", "def f():\n    pass\n")
    run(repo)
    con = sqlite3.connect(index_store.INDEX_DB_PATH)
    con.executescript(
        "DROP TABLE symbols; DROP TABLE edges; DROP TABLE file_hashes; DROP TABLE file_deps;"
        "CREATE TABLE symbols(id INTEGER PRIMARY KEY, name TEXT, kind TEXT, file TEXT, lineno INT,"
        " end_lineno INT, parent TEXT, file_hash TEXT, updated_at DATETIME);"
        "CREATE TABLE edges(id INTEGER PRIMARY KEY, source_id INT, target_id INT, target_name TEXT,"
        " edge_type TEXT, resolved BOOL DEFAULT 0);"
        "CREATE TABLE file_hashes(path TEXT PRIMARY KEY, content_hash TEXT NOT NULL, updated_at DATETIME);"
        "INSERT INTO symbols(name, kind, file, lineno) VALUES('stale', 'function', 'a.py', 1);"
    )
    con.commit()
    con.close()
    assert run(repo).files_changed == 1
    conn = index_store._get_connection()
    assert conn.execute("SELECT COUNT(*) FROM symbols WHERE name = 'stale'").fetchone()[0] == 0
    conn.close()


def test_call_tree_marks_cycles_and_reports_external(repo):
    write(repo / "a.py", "def a():\n    b()\n    len([])\n    ext.call()\ndef b():\n    a()\n")
    run(repo)
    conn = index_store._get_connection()
    sid = conn.execute("SELECT id FROM symbols WHERE name = 'a'").fetchone()[0]
    conn.close()
    tree = index_store.call_tree(sid, "callee", max_depth=4)
    assert tree.root.children[0].name == "b"
    assert tree.root.children[0].children[0].cycle is True
    assert tree.external == ["ext.call"]  # builtins are not reported
    assert index_store.call_tree(sid, "callee", max_depth=0).root.children == []


def test_resolution_stats(repo):
    write(repo / "a.py", "def f():\n    return g()\ndef g():\n    return 1\n")
    run(repo)
    stats = index_store.resolution_stats()
    assert stats["resolution_rate"] == 1.0 and stats["by_confidence"]["exact"] == 1
