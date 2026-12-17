from gitscribe.core.indexer.index_store import SearchResult, _fuse, _lexical_rank, _tokens


def row(name, file="a.py", parent=None, doc=None, lineno=1):
    return {"name": name, "file": file, "parent": parent, "doc": doc, "lineno": lineno}


def test_tokens_split_snake_and_camel():
    assert _tokens("parseHTTPResponse_v2") == {"parse", "http", "response", "v", "2"}


def test_name_hit_beats_path_hit():
    ranked = _lexical_rank("resolve edges", [row("resolve_edges"), row("other", file="resolve/edges.py")])
    assert ranked[0][1]["name"] == "resolve_edges" and ranked[0][0] > ranked[1][0]


def test_docstring_is_searchable_and_prefix_matches():
    ranked = _lexical_rank("resolving", [row("x", doc="Resolve call edges"), row("y")])
    assert [r["name"] for _, r in ranked] == ["x"]


def test_deterministic_ties():
    ranked = _lexical_rank("a", [row("a", file="z.py"), row("a", file="b.py")])
    assert [r["file"] for _, r in ranked] == ["b.py", "z.py"]


def test_fusion_prefers_items_in_both_lists():
    mk = lambda i: SearchResult(symbol_id=i, name=f"n{i}", kind="function", file="f.py", lineno=1, score=0)
    fused = _fuse([mk(1), mk(2)], [mk(2), mk(3)], 3)
    assert fused[0].symbol_id == 2 and 0 < fused[0].score <= 1
