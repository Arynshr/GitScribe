"""Real-file indexing on fixture repos. Embedding is replaced by a spy (no model
download); parsing, hashing, SQLite and edge resolution are real."""

from __future__ import annotations

import numpy as np
import pytest

from gitscribe.core.indexer import index_store

pytestmark = pytest.mark.real_git
CFG = {"embedding": {"provider": "local", "model": "harness"}}


class EmbedSpy:
    def __init__(self, fail_first: bool = False):
        self.calls: list[list[tuple[str, str]]] = []
        self.fail_first = fail_first

    def __call__(self, syms, cfg):
        self.calls.append([(s.file, s.name) for s in syms])
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("injected embed crash")
        return [np.zeros(4) for _ in syms]


@pytest.fixture
def idx(tmp_path, monkeypatch):
    monkeypatch.setattr(index_store, "INDEX_DB_PATH", tmp_path / "idx" / "index.db")

    def run(repo, spy=None, **kw):
        spy = spy or EmbedSpy()
        monkeypatch.setattr(index_store, "embed_symbols", spy)
        return index_store.reindex(str(repo), CFG, **kw), spy

    return run


def _rows(sql, *args):
    conn = index_store._get_connection()
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def test_monorepo_symbols_and_edge_resolution(make_fixture, idx, golden):
    fx = make_fixture("monorepo")
    result, _ = idx(fx.path)
    assert result.files_changed == 3
    funcs = sorted(r["name"] for r in _rows("SELECT name FROM symbols WHERE kind IN ('function','method')"))
    assert funcs == ["entry", "handle", "handle", "util", "util"]

    edges = _rows(
        """SELECT s.name AS src, s.file AS sfile, e.target_name, e.resolved, t.file AS tfile
           FROM edges e JOIN symbols s ON s.id = e.source_id
           LEFT JOIN symbols t ON t.id = e.target_id WHERE e.edge_type = 'calls'"""
    )
    for e in edges:
        if e["src"] == "handle":  # same-file target exists: must resolve within the same file
            assert e["resolved"] and e["tfile"] == e["sfile"]
        if e["src"] == "entry":  # `handle` is ambiguous across packages: never mis-resolve
            assert not e["resolved"] and e["tfile"] is None
    total = len(edges)
    resolved = sum(1 for e in edges if e["resolved"])
    golden("index_monorepo", {"functions": funcs, "call_edges": total, "resolved": resolved})


def test_second_run_is_skipped(make_fixture, idx):
    fx = make_fixture("monorepo")
    idx(fx.path)
    result, spy = idx(fx.path)
    assert result.skipped_entirely and spy.calls == []


def test_incremental_touches_only_changed_file(make_fixture, idx):
    fx = make_fixture("monorepo")
    idx(fx.path)
    target = fx.path / "packages" / "svc_b" / "core.py"
    target.write_text(target.read_text() + "\n\ndef extra():\n    return 0\n")
    result, spy = idx(fx.path)
    assert result.files_changed == 1
    assert len(spy.calls) == 1 and {f for f, _ in spy.calls[0]} == {str(target)}


def test_rename_does_not_reembed_whole_repo(make_fixture, idx):
    fx = make_fixture("monorepo")
    idx(fx.path)
    old = fx.path / "packages" / "svc_b" / "core.py"
    new = old.with_name("core2.py")
    old.rename(new)
    _, spy = idx(fx.path)
    embedded = {f for call in spy.calls for f, _ in call}
    assert embedded == {str(new)}
    assert not _rows("SELECT 1 FROM symbols WHERE file = ?", str(old))


def test_crash_mid_index_recovers(make_fixture, idx):
    fx = make_fixture("monorepo")
    with pytest.raises(RuntimeError, match="injected"):
        idx(fx.path, spy=EmbedSpy(fail_first=True))
    idx(fx.path)
    assert len(_rows("SELECT id FROM symbols WHERE kind IN ('function','method','class')")) == 5
    assert len(_rows("SELECT symbol_id FROM embeddings")) == 5


def test_empty_repo_indexes_nothing(make_fixture, idx):
    fx = make_fixture("empty")
    result, spy = idx(fx.path)
    assert result.files_changed == 0 and spy.calls == []


def test_syntax_error_file_is_skipped(make_fixture, idx):
    fx = make_fixture("monorepo")
    (fx.path / "broken.py").write_text("def (:\n")
    result, _ = idx(fx.path)
    assert result.files_changed == 4


def test_non_utf8_source_file_is_skipped(make_fixture, idx):
    fx = make_fixture("latin1_content")
    result, _ = idx(fx.path)
    assert result.files_changed >= 2
