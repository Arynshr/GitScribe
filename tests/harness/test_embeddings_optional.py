"""instructions.md section 4, 'Degrade, don't fail': with no embeddings installed the
index still builds and search falls back to lexical retrieval."""

from __future__ import annotations

import pytest

from gitscribe.core.indexer import embedder, index_store

CFG = {"embedding": {"provider": "local", "model": "harness"}}


@pytest.fixture
def no_embeddings(monkeypatch, tmp_path):
    monkeypatch.setattr(index_store, "INDEX_DB_PATH", tmp_path / "idx" / "index.db")

    def _missing(_name):
        raise embedder.EmbeddingsUnavailable("not installed")

    monkeypatch.setattr(embedder, "_get_local_model", _missing)


def test_index_builds_without_embeddings(make_fixture, no_embeddings):
    fx = make_fixture("monorepo")
    result = index_store.reindex(str(fx.path), CFG)
    assert result.files_changed == 3
    conn = index_store._get_connection()
    try:
        assert conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0] > 0
        assert conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0] == 0
    finally:
        conn.close()


def test_search_falls_back_to_lexical(make_fixture, no_embeddings):
    fx = make_fixture("monorepo")
    index_store.reindex(str(fx.path), CFG)
    hits = index_store.search("handle util", CFG, top_k=10)
    assert {h.name for h in hits} == {"handle", "util"}
    assert hits == index_store.search("handle util", CFG, top_k=10)  # deterministic
    assert all(0 < h.score <= 1 for h in hits)


def test_lexical_search_splits_identifiers(make_fixture, no_embeddings):
    fx = make_fixture("monorepo")
    index_store.reindex(str(fx.path), CFG)
    assert [h.name for h in index_store.search("entry api", CFG)][0] == "entry"
    assert index_store.search("zzzz", CFG) == []
    assert index_store.search("", CFG) == []


def test_schema_version_is_stamped(make_fixture, no_embeddings):
    fx = make_fixture("empty")
    index_store.reindex(str(fx.path), CFG)
    conn = index_store._get_connection()
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == index_store.INDEX_SCHEMA_VERSION
    finally:
        conn.close()


def test_newer_schema_fails_closed(make_fixture, no_embeddings):
    fx = make_fixture("empty")
    index_store.reindex(str(fx.path), CFG)
    conn = index_store._get_connection()
    conn.execute(f"PRAGMA user_version = {index_store.INDEX_SCHEMA_VERSION + 1}")
    conn.commit()
    conn.close()
    with pytest.raises(index_store.IndexSchemaError):
        index_store._get_connection()
