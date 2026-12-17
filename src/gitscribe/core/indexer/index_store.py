"""
Typed request/response models (Pydantic), consistent with state.py's
pattern — not raw dicts across the public boundary.
"""

from __future__ import annotations

import builtins
import json
import math
import os
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel

from gitscribe.core import paths
from gitscribe.core.indexer import merkle, modules as module_index, scope as index_scope
from gitscribe.core.indexer.embedder import (
    MODEL_NAME,
    EmbeddingsUnavailable,
    blob_to_vector,
    cosine_similarity,
    embed_symbols,
    vector_to_blob,
)
from gitscribe.core.indexer.graph_builder import CONFIDENCE_RANK, SymbolResolver, build_edges
from gitscribe.core.indexer.merkle import IndexRunResult
from gitscribe.core.indexer.parser import discover_python_files, parse_file
from gitscribe.core.progress import phase, progress
from gitscribe.core.telemetry import logger
from gitscribe.events import Emitter

# Per-repo state dir outside the repository (ADR 0008). The index is derived and
# rebuildable, so a legacy `Storage/` index is not migrated.
INDEX_DB_PATH = paths.state_file("gitscribe_index.db")
SCHEMA_PATH = Path(__file__).parent / "schema.sql"

Direction = Literal["caller", "callee"]


class SearchResult(BaseModel):
    symbol_id: int
    name: str
    kind: str
    file: str
    lineno: int
    score: float


class BlastRadiusResult(BaseModel):
    symbol_id: int
    name: str
    file: str
    depth: int
    direction: Direction = "callee"
    lineno: int = 0


class CallNode(BaseModel):
    """One node of a caller/callee tree. `confidence` is how the edge from its parent was
    resolved (exact / import / heuristic); `cycle` marks a node already on the path above it."""

    symbol_id: int
    name: str
    kind: str
    file: str
    lineno: int
    depth: int
    parent: str | None = None  # enclosing class, for methods
    confidence: str = ""
    cycle: bool = False
    truncated: int = 0  # children omitted by the per-node fan-out cap
    children: list[CallNode] = []


class CallTree(BaseModel):
    root: CallNode
    direction: Direction
    nodes: int
    truncated: bool = False  # the node budget was hit
    external: list[str] = []  # calls from the root that did not resolve inside the repo


class FileDep(BaseModel):
    file: str
    depth: int


def _get_connection() -> sqlite3.Connection:
    paths.ensure_private_dir(INDEX_DB_PATH.parent)
    conn = sqlite3.connect(INDEX_DB_PATH)
    paths.secure_file(INDEX_DB_PATH)
    conn.row_factory = sqlite3.Row
    previous_version = _check_schema_version(conn)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 5000")
    conn.executescript(SCHEMA_PATH.read_text())
    merkle.ensure_migrated(conn)
    if previous_version < INDEX_SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {INDEX_SCHEMA_VERSION}")
        conn.commit()
    return conn


# Bump together with a migration in merkle.ensure_migrated (or a successor) whenever
# schema.sql changes shape. 0 = database created before versioning existed.
# v2: additive `index_meta` table (coverage); no data migration
# v3: scoped call resolution (edges.receiver/confidence), import bindings, symbols.doc/bases,
#     file_deps, stat signatures. A pre-v3 index is cleared on open and rebuilt by `gitscribe index`.
INDEX_SCHEMA_VERSION = 3


class IndexSchemaError(RuntimeError):
    """The on-disk index was written by a newer GitScribe; fail closed, don't touch it."""


def _check_schema_version(conn: sqlite3.Connection) -> int:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version > INDEX_SCHEMA_VERSION:
        conn.close()
        raise IndexSchemaError(
            f"index schema v{version} is newer than supported v{INDEX_SCHEMA_VERSION}; "
            "upgrade GitScribe or rebuild the index"
        )
    return version


def init_schema() -> None:
    conn = _get_connection()
    conn.close()


def search(query: str, cfg: dict, top_k: int = 10) -> list[SearchResult]:
    from gitscribe.core.indexer.embedder import _get_local_model

    provider = cfg.get("embedding", {}).get("provider", "local")
    model_name = cfg.get("embedding", {}).get("model", MODEL_NAME)
    # Opt-in until the lexical-vs-embeddings ablation decides the default (roadmap, group 2).
    hybrid = bool((cfg.get("index") or {}).get("hybrid_search", False))
    if provider != "local":
        raise NotImplementedError("Hosted query embedding not yet implemented.")

    try:
        model = _get_local_model(model_name)
    except EmbeddingsUnavailable as exc:
        logger.warning("%s; falling back to lexical search", exc)
        return _lexical_search(query, top_k)
    query_vec = model.encode([query], convert_to_numpy=True)[0]

    conn = _get_connection()
    rows = conn.execute(
        "SELECT s.id, s.name, s.kind, s.file, s.lineno, e.vector "
        "FROM embeddings e JOIN symbols s ON s.id = e.symbol_id WHERE e.model = ?",
        (model_name,),
    ).fetchall()
    conn.close()

    if not rows:
        return _lexical_search(query, top_k)

    scored = [
        (row, cosine_similarity(query_vec, blob_to_vector(row["vector"])))
        for row in rows
    ]
    scored.sort(key=lambda pair: pair[1], reverse=True)

    semantic = [
        SearchResult(
            symbol_id=row["id"],
            name=row["name"],
            kind=row["kind"],
            file=row["file"],
            lineno=row["lineno"],
            score=score,
        )
        for row, score in scored[: top_k * 3 if hybrid else top_k]
    ]
    if hybrid:
        return _fuse(semantic, _lexical_search(query, top_k * 3), top_k)
    return semantic

_TOKEN_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")
_RRF_K = 60
# Field weights for lexical scoring: a hit in the symbol's own name matters most.
_FIELD_WEIGHTS = (("name", 3.0), ("parent", 2.0), ("doc", 1.5), ("file", 1.0))
_PREFIX_FACTOR = 0.7


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text or "")}


def _token_match(q: str, toks: set[str]) -> float:
    if q in toks:
        return 1.0
    if len(q) >= 4:
        for t in toks:
            if len(t) >= 4:
                common = len(os.path.commonprefix((q, t)))
                if common >= 5 and common >= 0.7 * min(len(q), len(t)):
                    return _PREFIX_FACTOR  # resolve ~ resolver ~ resolving, index ~ indexer
                if common >= 4 and common == min(len(q), len(t)):
                    return _PREFIX_FACTOR  # one token is a prefix of the other (path ~ paths)
    return 0.0


def _lexical_rank(query: str, rows: list[sqlite3.Row]) -> list[tuple[float, sqlite3.Row]]:
    """IDF-weighted, field-weighted token match over name, parent, docstring and path, in [0, 1].
    Deterministic: score desc, then name, file, line."""
    q = _tokens(query)
    if not q or not rows:
        return []
    per_row = []
    df: dict[str, int] = dict.fromkeys(q, 0)
    for row in rows:
        fields = {
            "name": _tokens(row["name"]),
            "parent": _tokens(row["parent"] or ""),
            "doc": _tokens(row["doc"] or ""),
            "file": _tokens(row["file"]),
        }
        best = {}
        for tok in q:
            score = max((w * _token_match(tok, fields[f]) for f, w in _FIELD_WEIGHTS), default=0.0)
            if score:
                best[tok] = score
                df[tok] += 1
        per_row.append((row, best))
    n = len(rows)
    idf = {t: math.log(1 + n / (1 + df[t])) for t in q}
    denom = sum(idf.values()) * _FIELD_WEIGHTS[0][1]
    scored = [
        (sum(idf[t] * s for t, s in best.items()) / denom, row)
        for row, best in per_row
        if best
    ]
    scored.sort(key=lambda t: (-t[0], t[1]["name"], t[1]["file"], t[1]["lineno"]))
    return scored


def _lexical_search(query: str, top_k: int) -> list[SearchResult]:
    """No-embeddings retrieval (see _lexical_rank)."""
    conn = _get_connection()
    rows = conn.execute(
        "SELECT id, name, kind, file, lineno, parent, doc FROM symbols "
        "WHERE kind IN ('function','class','method')"
    ).fetchall()
    conn.close()
    return [
        SearchResult(symbol_id=r["id"], name=r["name"], kind=r["kind"], file=r["file"],
                     lineno=r["lineno"], score=score)
        for score, r in _lexical_rank(query, rows)[:top_k]
    ]


def _fuse(semantic: list[SearchResult], lexical: list[SearchResult], top_k: int) -> list[SearchResult]:
    """Reciprocal-rank fusion, normalised to [0, 1] (1 = first in both lists)."""
    scores: dict[int, float] = {}
    by_id: dict[int, SearchResult] = {}
    for ranked in (semantic, lexical):
        for rank, res in enumerate(ranked):
            scores[res.symbol_id] = scores.get(res.symbol_id, 0.0) + 1.0 / (_RRF_K + rank + 1)
            by_id.setdefault(res.symbol_id, res)
    ceiling = 2.0 / (_RRF_K + 1)
    order = sorted(scores, key=lambda i: (-scores[i], by_id[i].name, by_id[i].file))
    return [by_id[i].model_copy(update={"score": scores[i] / ceiling}) for i in order[:top_k]]


_CALLEE_CTE = """
WITH RECURSIVE reach(id, depth) AS (
    SELECT ?, 0
    UNION
    SELECT e.target_id, r.depth + 1
    FROM edges e JOIN reach r ON e.source_id = r.id
    WHERE e.resolved = 1 AND r.depth < ?
)
SELECT s.id AS id, s.name AS name, s.file AS file, s.lineno AS lineno, MIN(reach.depth) AS depth
FROM reach JOIN symbols s ON s.id = reach.id
WHERE reach.id != ?
GROUP BY s.id
ORDER BY depth
"""

_CALLER_CTE = """
WITH RECURSIVE reach(id, depth) AS (
    SELECT ?, 0
    UNION
    SELECT e.source_id, r.depth + 1
    FROM edges e JOIN reach r ON e.target_id = r.id
    WHERE e.resolved = 1 AND r.depth < ?
)
SELECT s.id AS id, s.name AS name, s.file AS file, s.lineno AS lineno, MIN(reach.depth) AS depth
FROM reach JOIN symbols s ON s.id = reach.id
WHERE reach.id != ?
GROUP BY s.id
ORDER BY depth
"""


def blast_radius(symbol_id: int, max_depth: int = 3) -> list[BlastRadiusResult]:
    conn = _get_connection()
    results: list[BlastRadiusResult] = []
    for direction, cte in (("callee", _CALLEE_CTE), ("caller", _CALLER_CTE)):
        rows = conn.execute(cte, (symbol_id, max_depth, symbol_id)).fetchall()
        results.extend(
            BlastRadiusResult(
                symbol_id=row["id"],
                name=row["name"],
                file=row["file"],
                depth=row["depth"],
                direction=direction,
                lineno=row["lineno"] if row["lineno"] is not None else 0,
            )
            for row in rows
        )
    conn.close()

    results.sort(key=lambda r: (r.depth, r.direction, r.name))
    return results


def symbol_at(file: str, lineno: int) -> SearchResult | None:
    conn = _get_connection()
    row = conn.execute(
        "SELECT id, name, kind, file, lineno, end_lineno FROM symbols "
        "WHERE file = ? AND lineno <= ? AND (end_lineno IS NULL OR end_lineno >= ?) "
        "ORDER BY (COALESCE(end_lineno, lineno) - lineno) ASC LIMIT 1",
        (file, lineno, lineno),
    ).fetchone()
    conn.close()
    if row is None:
        return None
    return SearchResult(
        symbol_id=row["id"], name=row["name"], kind=row["kind"],
        file=row["file"], lineno=row["lineno"], score=0.0,
    )

_RANK_SQL = "CASE e.confidence WHEN 'exact' THEN 0 WHEN 'import' THEN 1 ELSE 2 END"
_RANK_NAME = {v: k for k, v in CONFIDENCE_RANK.items()}


def call_tree(
    symbol_id: int,
    direction: Direction = "callee",
    max_depth: int = 3,
    max_children: int = 20,
    max_nodes: int = 200,
    min_confidence: str = "heuristic",
    include_inherits: bool = False,
) -> CallTree:
    """Caller or callee hierarchy as a tree, so the path to each symbol is visible.

    Edges are grouped per symbol (best confidence wins), ordered by confidence then location.
    Cycles are marked and not expanded. `max_children` caps the fan-out per node and `max_nodes`
    the whole tree; both report what they cut instead of cutting silently. `min_confidence`
    ('exact' | 'import' | 'heuristic') drops weaker edges. Public API, additive.
    """
    if min_confidence not in CONFIDENCE_RANK:
        raise ValueError(f"min_confidence must be one of {sorted(CONFIDENCE_RANK)}")
    limit_rank = CONFIDENCE_RANK[min_confidence]
    types = ("calls", "inherits") if include_inherits else ("calls",)
    type_sql = ",".join("?" * len(types))
    near, far = ("e.source_id", "e.target_id") if direction == "callee" else ("e.target_id", "e.source_id")
    sql = (
        f"SELECT s.id, s.name, s.kind, s.file, s.lineno, s.parent, MIN({_RANK_SQL}) AS rank "
        f"FROM edges e JOIN symbols s ON s.id = {far} "
        f"WHERE {near} = ? AND e.resolved = 1 AND e.edge_type IN ({type_sql}) "
        "GROUP BY s.id HAVING rank <= ? ORDER BY rank, s.file, s.lineno, s.name"
    )
    conn = _get_connection()
    try:
        row = conn.execute(
            "SELECT id, name, kind, file, lineno, parent FROM symbols WHERE id = ?", (symbol_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"no symbol with id {symbol_id}")
        budget = [max_nodes - 1]
        exhausted = [False]

        def expand(node: CallNode, path: frozenset[int]) -> None:
            if node.depth >= max_depth:
                return
            kids = conn.execute(sql, (node.symbol_id, *types, limit_rank)).fetchall()
            if len(kids) > max_children:
                node.truncated = len(kids) - max_children
                kids = kids[:max_children]
            for kid in kids:
                if budget[0] <= 0:
                    exhausted[0] = True
                    node.truncated += 1
                    continue
                budget[0] -= 1
                child = CallNode(
                    symbol_id=kid["id"], name=kid["name"], kind=kid["kind"], file=kid["file"],
                    lineno=kid["lineno"], depth=node.depth + 1, parent=kid["parent"],
                    confidence=_RANK_NAME[kid["rank"]], cycle=kid["id"] in path,
                )
                node.children.append(child)
                if not child.cycle:
                    expand(child, path | {kid["id"]})

        root = CallNode(
            symbol_id=row["id"], name=row["name"], kind=row["kind"], file=row["file"],
            lineno=row["lineno"], depth=0, parent=row["parent"], children=[],
        )
        expand(root, frozenset({symbol_id}))
        external: list[str] = []
        if direction == "callee":
            for r in conn.execute(
                "SELECT receiver, target_name FROM edges WHERE source_id = ? "
                "AND edge_type = 'calls' AND resolved = 0 "
                "GROUP BY receiver, target_name ORDER BY receiver, target_name LIMIT 50",
                (symbol_id,),
            ):
                if not r["receiver"] and hasattr(builtins, r["target_name"]):
                    continue  # len(), print(), super(): noise, not a dependency
                external.append(f"{r['receiver']}.{r['target_name']}" if r["receiver"] else r["target_name"])
    finally:
        conn.close()

    def count(n: CallNode) -> int:
        return 1 + sum(count(c) for c in n.children)

    return CallTree(
        root=root, direction=direction, nodes=count(root), truncated=exhausted[0], external=external
    )


def file_dependencies(file: str, depth: int = 1) -> list[FileDep]:
    """Repo files that `file` imports (depth 1) or reaches through imports (depth > 1)."""
    return _walk_file_deps(file, "dst_file", "src_file", depth)


def file_dependents(file: str, depth: int = 1) -> list[FileDep]:
    """Repo files that import `file`, directly or (depth > 1) transitively: the file-level
    blast radius."""
    return _walk_file_deps(file, "src_file", "dst_file", depth)


def match_indexed_file(file: str) -> str | None:
    """The indexed path that `file` names, however it was spelled (relative, absolute, ./x)."""
    conn = _get_connection()
    try:
        wanted = os.path.abspath(file)
        for r in conn.execute("SELECT path FROM file_hashes"):
            if r["path"] == file or os.path.abspath(r["path"]) == wanted:
                return r["path"]
        return None
    finally:
        conn.close()


def _walk_file_deps(start: str, out_col: str, in_col: str, depth: int) -> list[FileDep]:
    start = match_indexed_file(start) or start
    conn = _get_connection()
    try:
        seen = {start}
        frontier = [start]
        found: list[FileDep] = []
        for level in range(1, max(depth, 1) + 1):
            nxt: list[str] = []
            for chunk in _chunks(frontier):
                marks = ",".join("?" * len(chunk))
                for r in conn.execute(
                    f"SELECT DISTINCT {out_col} AS f FROM file_deps WHERE {in_col} IN ({marks})", chunk
                ):
                    if r["f"] not in seen:
                        seen.add(r["f"])
                        nxt.append(r["f"])
            found.extend(FileDep(file=f, depth=level) for f in sorted(nxt))
            frontier = nxt
            if not frontier:
                break
        return found
    finally:
        conn.close()


def import_cycles() -> list[list[str]]:
    """Groups of files that import each other (directly or through a chain)."""
    conn = _get_connection()
    try:
        graph: dict[str, set[str]] = {}
        for r in conn.execute("SELECT src_file, dst_file FROM file_deps"):
            graph.setdefault(r["src_file"], set()).add(r["dst_file"])
    finally:
        conn.close()
    return module_index.find_cycles(graph)


def resolution_stats() -> dict:
    """How well the call graph resolved, by confidence. Public API, additive."""
    conn = _get_connection()
    try:
        calls = conn.execute("SELECT COUNT(*) FROM edges WHERE edge_type = 'calls'").fetchone()[0]
        by_conf = {
            (r["confidence"] or "unresolved"): r["n"]
            for r in conn.execute(
                "SELECT CASE WHEN resolved = 1 THEN COALESCE(confidence, 'heuristic') END AS confidence, "
                "COUNT(*) AS n FROM edges WHERE edge_type = 'calls' GROUP BY 1"
            )
        }
        deps = conn.execute("SELECT COUNT(*) FROM file_deps").fetchone()[0]
    finally:
        conn.close()
    resolved = sum(n for k, n in by_conf.items() if k != "unresolved")
    return {
        "call_edges": calls,
        "resolved_call_edges": resolved,
        "resolution_rate": round(resolved / calls, 4) if calls else None,
        "by_confidence": by_conf,
        "file_dependencies": deps,
    }


def needs_reindex(repo_root: str = ".") -> bool:
    conn = _get_connection()
    try:
        files = discover_python_files(repo_root)
        current, _ = merkle.compute_leaf_hashes_cached(conn, files)
        root_hash = merkle.compute_root_hash(current)
        return merkle.get_last_root_hash(conn) != root_hash
    finally:
        conn.close()


_DOC_CAP = 200
_CHUNK = 500


def _chunks(items, size: int = _CHUNK):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _delete_symbols_for_files(conn, paths: set[str], commit: bool = True) -> None:
    """Delete the symbols of `paths`. Edges from other files that pointed at them are kept,
    unresolved, so they can be re-resolved (a plain delete would cascade them away)."""
    if not paths:
        return
    ids: list[int] = []
    for chunk in _chunks(sorted(paths)):
        marks = ",".join("?" * len(chunk))
        ids.extend(r["id"] for r in conn.execute(f"SELECT id FROM symbols WHERE file IN ({marks})", chunk))
    for chunk in _chunks(ids):
        marks = ",".join("?" * len(chunk))
        conn.execute(
            f"UPDATE edges SET target_id = NULL, resolved = 0, confidence = NULL WHERE target_id IN ({marks})",
            chunk,
        )
        conn.execute(f"DELETE FROM symbols WHERE id IN ({marks})", chunk)
    if commit:
        conn.commit()


def _symbol_like(row) -> SimpleNamespace:
    bases = row["bases"].split(",") if row["bases"] else []
    return SimpleNamespace(
        name=row["name"], file=row["file"], kind=row["kind"], parent=row["parent"], bases=bases
    )


def _load_resolver(conn, repo_root: str) -> SymbolResolver:
    """A resolver over everything currently in the index (symbols, import bindings, module map)."""
    rows = conn.execute(
        "SELECT id, name, kind, file, parent, bases, bound_as, bind_to, import_level, imp_kind FROM symbols"
    ).fetchall()
    symbols, bindings = [], {}
    for r in rows:
        if r["kind"] == "import":
            if r["bound_as"] and r["bind_to"]:
                bindings.setdefault(r["file"], {})[r["bound_as"]] = (
                    r["bind_to"], r["import_level"], r["imp_kind"] == "from",
                )
            continue
        symbols.append((r["id"], _symbol_like(r)))
    files = {r[0] for r in conn.execute("SELECT path FROM file_hashes")} | {r["file"] for r in rows}
    return SymbolResolver(symbols, bindings=bindings, modules=module_index.ModuleIndex(files, repo_root))


def _dependents_of(conn, files: set[str]) -> set[str]:
    out: set[str] = set()
    for chunk in _chunks(sorted(files)):
        marks = ",".join("?" * len(chunk))
        out.update(
            r[0] for r in conn.execute(f"SELECT src_file FROM file_deps WHERE dst_file IN ({marks})", chunk)
        )
    return out


def _rebuild_file_deps(conn, resolver: SymbolResolver, files: set[str] | None) -> None:
    """Recompute file_deps from the import symbols: for `files`, or everything when None."""
    index = resolver._modules
    if index is None:
        return
    if files is None:
        conn.execute("DELETE FROM file_deps")
        rows = conn.execute(
            "SELECT file, name, bound_as, bind_to, import_level, imp_kind FROM symbols WHERE kind = 'import'"
        ).fetchall()
    else:
        rows = []
        for chunk in _chunks(sorted(files)):
            marks = ",".join("?" * len(chunk))
            conn.execute(f"DELETE FROM file_deps WHERE src_file IN ({marks})", chunk)
            rows.extend(
                conn.execute(
                    "SELECT file, name, bound_as, bind_to, import_level, imp_kind FROM symbols "
                    f"WHERE kind = 'import' AND file IN ({marks})", chunk,
                ).fetchall()
            )
    pairs = {
        (r["file"], dst)
        for r in rows
        for dst in module_index.import_targets(
            index, r["file"], r["name"], r["bound_as"], r["bind_to"], r["import_level"], r["imp_kind"]
        )
    }
    conn.executemany("INSERT OR IGNORE INTO file_deps (src_file, dst_file) VALUES (?, ?)", sorted(pairs))


def _re_resolve(conn, resolver: SymbolResolver, names: set[str], files: set[str]) -> int:
    """Re-resolve existing call/inherit edges that a change may have affected: edges whose target
    name was added or removed, and every edge from a file that imports a changed file. Returns the
    number of edges whose target changed."""
    select = (
        "SELECT e.id, e.edge_type, e.target_name, e.receiver, e.target_id, e.confidence, "
        "s.file AS file, s.parent AS parent FROM edges e JOIN symbols s ON s.id = e.source_id "
        "WHERE e.edge_type IN ('calls', 'inherits') AND "
    )
    rows = {}
    for chunk in _chunks(sorted(names)):
        for r in conn.execute(select + f"e.target_name IN ({','.join('?' * len(chunk))})", chunk):
            rows[r["id"]] = r
    for chunk in _chunks(sorted(files)):
        for r in conn.execute(select + f"s.file IN ({','.join('?' * len(chunk))})", chunk):
            rows[r["id"]] = r
    changed = 0
    for r in rows.values():
        if r["edge_type"] == "calls":
            target, conf = resolver.resolve_call(r["receiver"], r["target_name"], r["file"], r["parent"])
        else:
            target, conf = resolver.resolve_class(r["target_name"], r["file"])
        if (target, conf) != (r["target_id"], r["confidence"]):
            conn.execute(
                "UPDATE edges SET target_id = ?, resolved = ?, confidence = ? WHERE id = ?",
                (target, target is not None, conf, r["id"]),
            )
            changed += 1
    return changed


def _scope_predicate(paths: list[str]):
    """True for files equal to, or under, any of `paths` (resolved, so it is
    independent of how repo_root/file paths were spelled)."""
    roots = [Path(p).resolve() for p in paths]

    def in_scope(file: str) -> bool:
        resolved = Path(file).resolve()
        return any(resolved == r or r in resolved.parents for r in roots)

    return in_scope


def _db_bytes() -> int:
    total = 0
    for suffix in ("", "-wal"):
        try:
            total += Path(str(INDEX_DB_PATH) + suffix).stat().st_size
        except OSError:
            pass
    return total


def _read_coverage(conn: sqlite3.Connection) -> index_scope.Coverage:
    rows = dict(conn.execute("SELECT key, value FROM index_meta").fetchall())
    try:
        return index_scope.Coverage(
            status=rows.get("status", "complete"),
            partial_reasons=json.loads(rows.get("partial_reasons", "[]")),
            include=json.loads(rows.get("include", "[]")),
            exclude=json.loads(rows.get("exclude", "[]")),
        )
    except (json.JSONDecodeError, TypeError):
        return index_scope.Coverage()


def _write_coverage(
    conn: sqlite3.Connection, scope: index_scope.IndexScope, reasons: list[str], commit: bool = True
) -> None:
    values = {
        "status": "partial" if reasons else "complete",
        "partial_reasons": json.dumps(reasons),
        "include": json.dumps(list(scope.include)),
        "exclude": json.dumps(list(scope.exclude)),
    }
    for key, value in values.items():
        conn.execute(
            "INSERT INTO index_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )
    if commit:
        conn.commit()


def coverage() -> index_scope.Coverage:
    """What the index covers (scope) and whether it is complete. Public API, additive."""
    conn = _get_connection()
    try:
        return _read_coverage(conn)
    finally:
        conn.close()


def _merge_reasons(new: list[str], carried: list[str]) -> list[str]:
    """Union keyed by the limit name (text before ' ('); the new text wins."""
    merged = {r.split(" (")[0]: r for r in carried}
    merged.update({r.split(" (")[0]: r for r in new})
    return [merged[k] for k in sorted(merged)]


def reindex(
    repo_root: str,
    cfg: dict,
    force: bool = False,
    paths: list[str] | None = None,
    emitter: Emitter | None = None,
) -> IndexRunResult:
    """`paths` limits the run to those files/folders. Everything outside the
    scope is left untouched (never treated as removed), and a scoped run is
    recorded with a `scoped:` root hash so it can't make a later full run
    wrongly skip itself.

    `cfg["index"]` narrows what is indexed (include/exclude) and bounds its size
    (max_files / max_symbols / max_db_mb / max_embed_symbols). A limit that is hit never
    truncates silently: the result is `partial` with the reasons, stored in `index_meta` and
    reported by `coverage()`. A partial run records a `partial:` root hash so it is never
    mistaken for a complete one. A full run drops files that fell out of the scope or cap.

    Incremental (v3): unchanged files are not re-read (stat signature), only changed files are
    re-parsed, and only the edges a change can affect are re-resolved. Parsing and embedding
    happen before any write; every write of a run is one transaction, so a crash or error
    leaves the previous index intact."""
    conn = _get_connection()
    try:
        return _reindex(conn, repo_root, cfg, force, paths, emitter)
    except BaseException:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def _reindex(conn, repo_root, cfg, force, paths, emitter) -> IndexRunResult:
    start = time.perf_counter()
    in_scope = _scope_predicate(paths) if paths else None
    scope, limits = index_scope.from_config(cfg)
    stored = _read_coverage(conn)
    reasons: list[str] = []

    with phase(emitter, "discover") as info:
        found = [f for f in discover_python_files(repo_root) if index_scope.allows(f, repo_root, scope)]
        files, dropped = index_scope.apply_file_cap(
            [f for f in found if in_scope is None or in_scope(f)], limits.max_files
        )
        if dropped:
            reasons.append(f"max_files ({limits.max_files}): {dropped} file(s) not indexed")
        info["files"] = len(files)

    with phase(emitter, "hash"):
        current, stat_updates = merkle.compute_leaf_hashes_cached(conn, files)
        root_hash = merkle.compute_root_hash(current)
        if in_scope:
            root_hash = f"scoped:{root_hash}"

    def unchanged() -> IndexRunResult:
        return IndexRunResult(
            files_changed=0, files_skipped=len(files), duration_s=0.0, skipped_entirely=True,
            partial=stored.is_partial, partial_reasons=stored.partial_reasons,
        )

    if not force and in_scope is None and merkle.get_last_root_hash(conn) == root_hash:
        if stat_updates:  # content identical, stat moved (touch/checkout): remember it
            merkle.sync_file_hashes(conn, merkle.HashDiff(), current, stat_updates)
        return unchanged()

    diff = merkle.diff_against_stored(conn, current, in_scope)
    if force:
        diff = merkle.HashDiff(changed=set(current), added=set(), removed=set())

    if in_scope and diff.is_empty:
        return unchanged()

    gone = diff.touched | diff.removed
    # sorted: symbol ids must not depend on set iteration order
    touched = sorted(diff.touched)

    sym_counts = {r[0]: r[1] for r in conn.execute("SELECT file, COUNT(*) FROM symbols GROUP BY file")}
    emb_counts = {
        r[0]: r[1]
        for r in conn.execute(
            "SELECT s.file, COUNT(*) FROM embeddings e JOIN symbols s ON s.id = e.symbol_id GROUP BY s.file"
        )
    }
    base_symbols = sum(n for f, n in sym_counts.items() if f not in gone)
    base_embeddings = sum(n for f, n in emb_counts.items() if f not in gone)

    # -- parse (no writes) ---------------------------------------------------------------------
    deferred: list[str] = []
    parsed: dict[str, list] = {}
    new_count = 0
    with phase(emitter, "parse") as info:
        for i, path in enumerate(touched, 1):
            progress(emitter, "parse", i, len(touched), path)
            if limits.max_symbols is not None and base_symbols + new_count >= limits.max_symbols:
                deferred.append(path)  # checked per file; not hashed, so the next run retries it
                continue
            try:
                symbols = parse_file(path)
            except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
                # one unparseable file must not abort the whole index (degrade, don't fail)
                logger.warning("skipping %s: %s", path, exc)
                symbols = []
            parsed[path] = symbols
            new_count += len(symbols)
        info["files"], info["symbols"] = len(touched) - len(deferred), new_count

    if deferred:
        reasons.append(f"max_symbols ({limits.max_symbols}): {len(deferred)} file(s) not parsed")
        diff.changed.difference_update(deferred)
        diff.added.difference_update(deferred)

    # -- embed (no writes; slow, so it must not hold the write lock) ----------------------------
    embed_syms = [
        sym for path in touched for sym in parsed.get(path, []) if sym.kind in ("function", "class", "method")
    ]
    vectors: list = []
    if embed_syms:
        allowed, why = index_scope.embedding_allowance(len(embed_syms), base_embeddings, _db_bytes(), limits)
        reasons.extend(why)
        embed_syms = embed_syms[:allowed]
    if embed_syms:
        with phase(emitter, "embed") as info:
            try:
                vectors = embed_symbols(embed_syms, cfg)
            except EmbeddingsUnavailable as exc:
                logger.warning("%s; indexed symbols and edges without embeddings (after installing the extra, run `gitscribe index --force`)", exc)
                embed_syms, vectors = [], []
            info["symbols"] = len(embed_syms)
    model_name = cfg.get("embedding", {}).get("model", MODEL_NAME)

    # Limits hit in earlier runs that this run did not revisit stay reported:
    # embedding limits on a normal run, every limit on a --path run. `--force` starts clean.
    if force:
        carried: list[str] = []
    elif in_scope:
        carried = stored.partial_reasons
    else:
        carried = [r for r in stored.partial_reasons if r.startswith(("max_embed_symbols", "max_db_mb"))]
    reasons = _merge_reasons(reasons, carried)
    if reasons:
        root_hash = f"partial:{root_hash}"

    # -- write: one transaction ----------------------------------------------------------------
    conn.execute("BEGIN IMMEDIATE")
    removed_names: set[str] = set()
    for chunk in _chunks(sorted(gone)):
        marks = ",".join("?" * len(chunk))
        removed_names.update(
            r[0] for r in conn.execute(f"SELECT DISTINCT name FROM symbols WHERE file IN ({marks})", chunk)
        )
    dependents_before = _dependents_of(conn, gone)
    _delete_symbols_for_files(conn, gone, commit=False)
    if deferred:
        # Their symbols were deleted above; drop any stored hash too, or an unchanged file
        # (e.g. after --force) would look up to date and never be retried.
        conn.executemany("DELETE FROM file_hashes WHERE path = ?", [(p,) for p in deferred])

    new_symbols_with_ids: list[tuple[int, object]] = []
    for path in touched:
        for sym in parsed.get(path, []):
            cur = conn.execute(
                """INSERT INTO symbols (name, kind, file, lineno, end_lineno, parent, file_hash,
                                        doc, bases, bound_as, bind_to, import_level, imp_kind)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    sym.name, sym.kind, sym.file, sym.lineno, sym.end_lineno, sym.parent, current[path],
                    (sym.docstring or "")[:_DOC_CAP] or None, ",".join(sym.bases) or None,
                    sym.bound_as, sym.bind_to, sym.import_level, sym.imp_kind,
                ),
            )
            new_symbols_with_ids.append((cur.lastrowid, sym))

    if new_symbols_with_ids or gone:
        with phase(emitter, "link") as info:
            resolver = _load_resolver(conn, repo_root)
            edges = build_edges(new_symbols_with_ids, resolver=resolver)
            conn.executemany(
                """INSERT INTO edges (source_id, target_id, target_name, edge_type, resolved, receiver, confidence)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (e.source_id, e.target_id, e.target_name, e.edge_type, e.target_id is not None,
                     e.receiver, e.confidence)
                    for e in edges
                ],
            )
            # file-level dependencies: everything when the set of files changed (an import may
            # now resolve, or stop resolving), otherwise just the re-parsed files
            full_deps = bool(diff.added or diff.removed or force)
            _rebuild_file_deps(conn, resolver, None if full_deps else set(touched))
            affected_names = removed_names | {s.name for _, s in new_symbols_with_ids}
            affected_files = (dependents_before | _dependents_of(conn, gone | set(touched))) - set(touched)
            re_resolved = _re_resolve(conn, resolver, affected_names, affected_files)
            info["edges"] = len(edges)
            info["re_resolved"] = re_resolved

    if embed_syms:
        embed_ids = [sid for sid, s in new_symbols_with_ids if s.kind in ("function", "class", "method")]
        for sid, vec in zip(embed_ids[: len(vectors)], vectors, strict=True):
            conn.execute(
                """INSERT INTO embeddings (symbol_id, vector, model) VALUES (?, ?, ?)
                   ON CONFLICT(symbol_id) DO UPDATE SET vector = excluded.vector, model = excluded.model""",
                (sid, vector_to_blob(vec), model_name),
            )

    with phase(emitter, "finalize"):
        merkle.sync_file_hashes(conn, diff, current, stat_updates, commit=False)
        merkle.record_run(conn, root_hash, len(diff.touched), len(files) - len(diff.touched), commit=False)
        _write_coverage(conn, scope, reasons, commit=False)
        conn.commit()

    return IndexRunResult(
        files_changed=len(diff.touched),
        files_skipped=len(files) - len(diff.touched),
        duration_s=time.perf_counter() - start,
        partial=bool(reasons),
        partial_reasons=reasons,
        files_deferred=len(deferred),
    )
