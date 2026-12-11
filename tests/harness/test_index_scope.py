"""Batch C / ADR 0009: index scope and limits."""

from __future__ import annotations

import textwrap

import pytest

from gitscribe.core.indexer import embedder, index_store as ix, scope as sc

# --- pure -----------------------------------------------------------------------


def test_from_config_defaults_are_unlimited_and_unscoped():
    scope, limits = sc.from_config({})
    assert not scope.is_restricted
    assert limits == sc.IndexLimits()


def test_allows_include_exclude_and_globs():
    scope, _ = sc.from_config(
        {"index": {"include": ["./src/", "tools\\x"], "exclude": ["src/gen", "**/test_*.py", "src/vendor/*"]}}
    )
    ok = {
        "/r/src/a.py": True, "/r/tools/x/y.py": True, "/r/docs/a.py": False, "/r/srcx/a.py": False,
        "/r/src/gen/a.py": False, "/r/src/generic/a.py": True, "/r/src/pkg/test_a.py": False,
        "/r/src/vendor/lib/z.py": False, "/r/src/test_top.py": False,
    }
    for path, expected in ok.items():
        assert sc.allows(path, "/r", scope) is expected, path


def test_file_cap_is_deterministic():
    assert sc.apply_file_cap(["c", "a", "b"], 2) == (["a", "b"], 1)
    assert sc.apply_file_cap(["b", "a"], None) == (["a", "b"], 0)


def test_embedding_allowance_reports_why():
    assert sc.embedding_allowance(100, 0, 0, sc.IndexLimits()) == (100, [])
    allowed, why = sc.embedding_allowance(100, 0, 0, sc.IndexLimits(max_embed_symbols=30))
    assert allowed == 30 and why[0].startswith("max_embed_symbols (30)")
    assert sc.embedding_allowance(100, 50, 0, sc.IndexLimits(max_embed_symbols=40))[0] == 0
    allowed, why = sc.embedding_allowance(100, 0, 1024 * 1024 - 1600 * 5, sc.IndexLimits(max_db_bytes=1024 * 1024))
    assert allowed == 5 and why[0].startswith("max_db_mb (1)")


# --- reindex end to end ---------------------------------------------------------


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(ix, "INDEX_DB_PATH", tmp_path / "index.db")

    def no_embeddings(symbols, cfg):
        raise embedder.EmbeddingsUnavailable("test")

    monkeypatch.setattr(ix, "embed_symbols", no_embeddings)
    root = tmp_path / "repo"
    (root / ".git").mkdir(parents=True)
    for i in range(5):
        _write(root, f"src/m{i}.py", f"def f{i}():\n    return {i}\n\ndef g{i}():\n    return f{i}()\n")
    _write(root, "tools/t.py", "def tool():\n    return 1\n")
    _write(root, "docs/d.py", "def doc():\n    return 1\n")
    monkeypatch.chdir(root)
    return root


def _write(root, rel, body):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body))


def _files():
    conn = ix._get_connection()
    try:
        return sorted(r[0] for r in conn.execute("SELECT DISTINCT file FROM symbols"))
    finally:
        conn.close()


def _count(table):
    queries = {
        "symbols": "SELECT COUNT(*) FROM symbols",
        "file_hashes": "SELECT COUNT(*) FROM file_hashes",
        "embeddings": "SELECT COUNT(*) FROM embeddings",
    }
    conn = ix._get_connection()
    try:
        return conn.execute(queries[table]).fetchone()[0]
    finally:
        conn.close()


def test_unrestricted_index_is_complete(repo):
    result = ix.reindex(".", {})
    assert not result.partial and len(_files()) == 7
    cov = ix.coverage()
    assert cov.status == "complete" and not cov.is_scoped
    assert ix.reindex(".", {}).skipped_entirely


def test_narrowing_scope_drops_out_of_scope_data(repo):
    ix.reindex(".", {})
    ix.reindex(".", {"index": {"include": ["src"], "exclude": ["src/m4.py"]}})
    assert _files() == [f"src/m{i}.py" for i in range(4)]
    cov = ix.coverage()
    assert cov.include == ["src"] and cov.exclude == ["src/m4.py"] and cov.is_scoped and not cov.is_partial


def test_max_files_makes_the_index_partial_not_silent(repo):
    cfg = {"index": {"include": ["src"], "max_files": 2}}
    result = ix.reindex(".", cfg)
    assert _files() == ["src/m0.py", "src/m1.py"]
    assert result.partial and result.partial_reasons[0].startswith("max_files (2): 3 file(s)")
    assert ix.coverage().is_partial
    assert ix.reindex(".", cfg).partial  # never reported as complete while the cap bites
    assert not ix.reindex(".", {"index": {"include": ["src"]}}).partial
    assert len(_files()) == 5 and not ix.coverage().is_partial


def test_max_symbols_defers_files_and_retries_them(repo):
    cfg = {"index": {"include": ["src"], "max_symbols": 4}}
    result = ix.reindex(".", cfg, force=True)
    assert result.partial and result.files_deferred == 3 and _count("symbols") == 4
    assert _count("file_hashes") == 2  # deferred files are not recorded as indexed
    assert not ix.reindex(".", {"index": {"include": ["src"]}}).partial
    assert len(_files()) == 5


def test_embedding_limits_are_reported_and_carried_until_force(repo, monkeypatch):
    import numpy as np

    monkeypatch.setattr(ix, "embed_symbols", lambda symbols, cfg: [np.zeros(4, dtype="float32") for _ in symbols])
    cfg = {"index": {"include": ["src"], "max_embed_symbols": 3}}
    result = ix.reindex(".", cfg, force=True)
    assert _count("embeddings") == 3 and result.partial_reasons[0].startswith("max_embed_symbols (3)")
    (repo / "src" / "m0.py").write_text("def f0():\n    return 99\n")
    assert any(r.startswith("max_embed_symbols") for r in ix.reindex(".", cfg).partial_reasons)
    assert not ix.reindex(".", {"index": {"include": ["src"]}}, force=True).partial


def test_db_size_budget_stops_embedding(repo, monkeypatch):
    import numpy as np

    monkeypatch.setattr(ix, "embed_symbols", lambda symbols, cfg: [np.zeros(4, dtype="float32") for _ in symbols])
    result = ix.reindex(".", {"index": {"include": ["src"], "max_db_mb": 0.0001}}, force=True)
    assert _count("embeddings") == 0 and result.partial
    assert result.partial_reasons[0].startswith("max_db_mb")


def test_path_scoped_run_keeps_earlier_partial_reasons(repo):
    cfg = {"index": {"include": ["src"], "max_files": 2}}
    ix.reindex(".", cfg)
    (repo / "src" / "m1.py").write_text("def f1():\n    return 42\n")
    result = ix.reindex(".", cfg, paths=["src/m1.py"])
    assert any(r.startswith("max_files") for r in result.partial_reasons)


def test_schema_version_bumped_and_older_index_upgrades(repo):
    import sqlite3

    assert ix.INDEX_SCHEMA_VERSION == 2
    ix.reindex(".", {})
    conn = sqlite3.connect(ix.INDEX_DB_PATH)
    conn.execute("DROP TABLE index_meta")
    conn.execute("PRAGMA user_version = 1")
    conn.commit()
    conn.close()
    assert not ix.reindex(".", {}, force=True).partial  # v1 index opens, table is recreated
    assert ix.coverage().status == "complete"
