"""Call-graph quality against GROUND TRUTH (not just a rate): every call site in a synthetic project
has a known correct target, or is known to be unresolvable. Precision must stay 1.0: resolving a call
to the wrong symbol is worse than leaving it unresolved (hardline: never mis-resolve)."""

from __future__ import annotations

import numpy as np
import pytest

from gitscribe import quality
from gitscribe.core.indexer import index_store

FILES = {
    "pkg/__init__.py": "from .base import Base\n",
    "pkg/base.py": (
        "class Base:\n    def run(self):\n        return self.step()\n"
        "    def step(self):\n        return helper()\n\n\ndef helper():\n    return 1\n"
    ),
    "pkg/child.py": (
        "import os\nfrom pkg import Base\nfrom pkg.base import helper as h\nimport pkg.base as pb\n\n\n"
        "class Child(Base):\n    def step(self):\n        super().step()\n        h()\n        pb.helper()\n"
        "        os.path.join('a')\n        return self.run()\n\n\n"
        "class Other:\n    def run(self):\n        return 2\n    def go(self):\n        self.run()\n\n\n"
        "def use(x):\n    x.get(1)\n    print(1)\n    x.step()\n    Child.step(None)\n"
    ),
    "main.py": (
        "from pkg.child import use\n\n\ndef main():\n    use(1)\n\n\n"
        "def unique_caller():\n    only_here()\n\n\ndef only_here():\n    return 0\n"
    ),
}

# (caller, receiver, called name) -> "file::Class.name" it must resolve to, or None (must NOT resolve)
TRUTH = {
    ("Base.run", "self", "step"): "pkg/base.py::Base.step",
    ("Base.step", "", "helper"): "pkg/base.py::helper",
    ("Child.step", "super", "step"): "pkg/base.py::Base.step",
    ("Child.step", "", "h"): "pkg/base.py::helper",
    ("Child.step", "pb", "helper"): "pkg/base.py::helper",
    ("Child.step", "os.path", "join"): None,  # external module
    ("Child.step", "", "super"): None,  # builtin
    ("Child.step", "self", "run"): "pkg/base.py::Base.run",  # inherited
    ("Other.go", "self", "run"): "pkg/child.py::Other.run",
    ("use", "x", "get"): None,  # common container method on an unknown object
    ("use", "", "print"): None,  # builtin
    ("use", "x", "step"): None,  # ambiguous: Base.step and Child.step
    ("use", "Child", "step"): "pkg/child.py::Child.step",
    ("main", "", "use"): "pkg/child.py::use",
    ("unique_caller", "", "only_here"): "main.py::only_here",
}


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    monkeypatch.setenv("GITSCRIBE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(index_store, "INDEX_DB_PATH", tmp_path / "state" / "gitscribe_index.db")
    monkeypatch.setattr(index_store, "embed_symbols", lambda syms, cfg: [np.zeros(4) for _ in syms])
    repo = tmp_path / "repo"
    for rel, text in FILES.items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(text)
    monkeypatch.chdir(repo)
    index_store.reindex(".", {"embedding": {"provider": "local", "model": "t"}})
    return repo


def _qual(parent, name):
    return f"{parent}.{name}" if parent else name


def _predicted():
    conn = index_store._get_connection()
    try:
        rows = conn.execute(
            """SELECT s.parent AS sp, s.name AS sn, e.receiver, e.target_name, t.file AS tf, t.parent AS tp, t.name AS tn
               FROM edges e JOIN symbols s ON s.id = e.source_id LEFT JOIN symbols t ON t.id = e.target_id
               WHERE e.edge_type = 'calls'"""
        ).fetchall()
    finally:
        conn.close()
    return {
        (_qual(r["sp"], r["sn"]), r["receiver"], r["target_name"]):
            (f"{r['tf']}::{_qual(r['tp'], r['tn'])}" if r["tf"] else None)
        for r in rows
    }


def test_resolution_has_perfect_precision_and_full_recall_on_ground_truth(indexed):
    m = quality.edge_metrics(_predicted(), TRUTH)
    assert m["call_sites"] == len(TRUTH)
    assert m["wrong"] == [] and m["spurious"] == [], m
    assert m["precision"] == 1.0 and m["recall"] == 1.0, m


def test_file_dependencies_and_cycles_match_the_known_import_structure(indexed):
    deps = {d.file for d in index_store.file_dependencies("main.py", depth=3)}
    assert {"pkg/child.py", "pkg/base.py", "pkg/__init__.py"} <= deps
    assert {d.file for d in index_store.file_dependents("pkg/base.py", depth=1)} >= {"pkg/child.py", "pkg/__init__.py"}
    assert index_store.import_cycles() == []


def test_unresolved_stays_visible_not_dropped(indexed):
    stats = index_store.resolution_stats()
    assert stats["by_confidence"].get("unresolved", 0) >= 5  # external/builtin/ambiguous are counted
    assert stats["resolved_call_edges"] + stats["by_confidence"]["unresolved"] == stats["call_edges"]
