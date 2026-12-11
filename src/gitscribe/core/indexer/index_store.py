"""
Typed request/response models (Pydantic), consistent with state.py's
pattern — not raw dicts across the public boundary.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Literal

from pydantic import BaseModel

from gitscribe.core.indexer import merkle, scope as index_scope
from gitscribe.core.indexer.embedder import (
    MODEL_NAME,
    EmbeddingsUnavailable,
    blob_to_vector,
    cosine_similarity,
    embed_symbols,
    vector_to_blob,
)
from gitscribe.core import paths
from gitscribe.core.indexer.graph_builder import SymbolResolver, build_edges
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
    if previous_version < INDEX_SCHEMA_VERSION:
        conn.execute(f"PRAGMA user_version = {INDEX_SCHEMA_VERSION}")
        conn.commit()
    return conn


# Bump together with a migration in merkle.ensure_migrated (or a successor) whenever
# schema.sql changes shape. 0 = database created before versioning existed.
INDEX_SCHEMA_VERSION = 2  # v2: additive `index_meta` table (coverage); no data migration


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

    return [
        SearchResult(
            symbol_id=row["id"],
            name=row["name"],
            kind=row["kind"],
            file=row["file"],
            lineno=row["lineno"],
            score=score,
        )
        for row, score in scored[:top_k]
    ]

_TOKEN_RE = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|\d+")


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text)}


def _lexical_search(query: str, top_k: int) -> list[SearchResult]:
    """No-embeddings retrieval: fraction of query tokens found in the symbol's name/path.
    Deterministic (score desc, then name, file, line)."""
    q = _tokens(query)
    if not q:
        return []
    conn = _get_connection()
    rows = conn.execute(
        "SELECT id, name, kind, file, lineno FROM symbols WHERE kind IN ('function','class','method')"
    ).fetchall()
    conn.close()
    scored = []
    for row in rows:
        hit = len(q & _tokens(f"{row['name']} {row['file']}")) / len(q)
        if hit > 0:
            scored.append((hit, row))
    scored.sort(key=lambda t: (-t[0], t[1]["name"], t[1]["file"], t[1]["lineno"]))
    return [
        SearchResult(symbol_id=r["id"], name=r["name"], kind=r["kind"], file=r["file"],
                     lineno=r["lineno"], score=score)
        for score, r in scored[:top_k]
    ]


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

def needs_reindex(repo_root: str = ".") -> bool:
    conn = _get_connection()
    init_schema()
    merkle.ensure_migrated(conn)
    files = discover_python_files(repo_root)
    current = merkle.compute_leaf_hashes(files)
    root_hash = merkle.compute_root_hash(current)
    result = merkle.get_last_root_hash(conn) != root_hash
    conn.close()
    return result


def _delete_symbols_for_files(conn, paths: set[str]) -> None:
    if not paths:
        return
    placeholders = ",".join("?" * len(paths))
    ids = [
        r["id"]
        for r in conn.execute(
            f"SELECT id FROM symbols WHERE file IN ({placeholders})", tuple(paths)
        )
    ]
    if not ids:
        return
    id_placeholders = ",".join("?" * len(ids))
    conn.execute(
        f"""UPDATE edges SET target_id = NULL, resolved = 0
            WHERE target_id IN ({id_placeholders})
              AND source_id NOT IN ({id_placeholders})""",
        (*ids, *ids),
    )
    conn.execute(f"DELETE FROM symbols WHERE id IN ({id_placeholders})", ids)
    conn.commit()

def _symbol_like(row) -> SimpleNamespace:
    return SimpleNamespace(name=row["name"], file=row["file"], kind=row["kind"])


def _reresolve_unresolved_edges(conn) -> None:
    """Re-run name resolution for edges left unresolved by file changes,
    now that touched files' symbols have fresh ids."""
    all_symbols = conn.execute("SELECT id, name, kind, file, parent FROM symbols").fetchall()
    resolver = SymbolResolver([(r["id"], _symbol_like(r)) for r in all_symbols])
    file_by_id = {r["id"]: r["file"] for r in all_symbols}  # avoid one query per edge below

    unresolved = conn.execute(
        "SELECT id, target_name, source_id FROM edges WHERE resolved = 0"
    ).fetchall()
    for edge in unresolved:
        source_file = file_by_id.get(edge["source_id"])
        if source_file is None:
            continue
        target_id = resolver.resolve(edge["target_name"], source_file)
        if target_id is not None:
            conn.execute(
                "UPDATE edges SET target_id = ?, resolved = 1 WHERE id = ?",
                (target_id, edge["id"]),
            )
    conn.commit()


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


def _write_coverage(conn: sqlite3.Connection, scope: index_scope.IndexScope, reasons: list[str]) -> None:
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

    `cfg["index"]` (Batch C) narrows what is indexed (include/exclude) and
    bounds its size (max_files / max_symbols / max_db_mb / max_embed_symbols).
    A limit that is hit never truncates silently: the result is `partial` with
    the reasons, stored in `index_meta` and reported by `coverage()`. A
    partial run records a `partial:` root hash so it is never mistaken for a
    complete one. A full run drops files that fell out of the scope or cap."""
    start = time.perf_counter()
    conn = _get_connection()
    init_schema()
    merkle.ensure_migrated(conn)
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
        current = merkle.compute_leaf_hashes(files)
        root_hash = merkle.compute_root_hash(current)
        if in_scope:
            root_hash = f"scoped:{root_hash}"

    if not force and in_scope is None and merkle.get_last_root_hash(conn) == root_hash:
        conn.close()
        return IndexRunResult(
            files_changed=0,
            files_skipped=len(files),
            duration_s=0.0,
            skipped_entirely=True,
            partial=stored.is_partial,
            partial_reasons=stored.partial_reasons,
        )

    diff = merkle.diff_against_stored(conn, current, in_scope)
    if force:
        diff = merkle.HashDiff(changed=set(current), added=set(), removed=set())

    if in_scope and diff.is_empty:
        conn.close()
        return IndexRunResult(
            files_changed=0,
            files_skipped=len(files),
            duration_s=0.0,
            skipped_entirely=True,
            partial=stored.is_partial,
            partial_reasons=stored.partial_reasons,
        )

    # sorted: symbol ids must not depend on set iteration order
    touched = sorted(diff.touched)
    _delete_symbols_for_files(conn, diff.touched | diff.removed)

    base_symbols = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    deferred: list[str] = []
    new_symbols_with_ids: list[tuple[int, object]] = []
    with phase(emitter, "parse") as info:
        for i, path in enumerate(touched, 1):
            progress(emitter, "parse", i, len(touched), path)
            if limits.max_symbols is not None and base_symbols + len(new_symbols_with_ids) >= limits.max_symbols:
                deferred.append(path)  # checked per file; not hashed, so the next run retries it
                continue
            try:
                parsed = parse_file(path)
            except (SyntaxError, UnicodeDecodeError, ValueError) as exc:
                # one unparseable file must not abort the whole index (degrade, don't fail)
                logger.warning("skipping %s: %s", path, exc)
                continue
            for sym in parsed:
                cur = conn.execute(
                    """INSERT INTO symbols (name, kind, file, lineno, end_lineno, parent, file_hash)
                       VALUES (?, ?, ?, ?, ?, ?, ?)""",
                    (sym.name, sym.kind, sym.file, sym.lineno, sym.end_lineno, sym.parent, current[path]),
                )
                new_symbols_with_ids.append((cur.lastrowid, sym))
        info["files"], info["symbols"] = len(touched) - len(deferred), len(new_symbols_with_ids)

    if deferred:
        reasons.append(f"max_symbols ({limits.max_symbols}): {len(deferred)} file(s) not parsed")
        diff.changed.difference_update(deferred)
        diff.added.difference_update(deferred)
        # Their symbols were deleted above; drop any stored hash too, or an unchanged
        # file (e.g. after --force) would look up to date and never be retried.
        conn.executemany("DELETE FROM file_hashes WHERE path = ?", [(p,) for p in deferred])
        conn.commit()

    if new_symbols_with_ids:
        with phase(emitter, "link") as info:
            all_symbols = conn.execute("SELECT id, name, kind, file, parent FROM symbols").fetchall()
            resolver = SymbolResolver([(r["id"], _symbol_like(r)) for r in all_symbols])
            file_by_sid = {sid: sym.file for sid, sym in new_symbols_with_ids}
            edges = build_edges(new_symbols_with_ids)
            for e in edges:
                source_file = file_by_sid.get(e.source_id, "")
                target_id = resolver.resolve(e.target_name, source_file)
                conn.execute(
                    """INSERT INTO edges (source_id, target_id, target_name, edge_type, resolved)
                       VALUES (?, ?, ?, ?, ?)""",
                    (e.source_id, target_id, e.target_name, e.edge_type, target_id is not None),
                )
            conn.commit()
            info["edges"] = len(edges)

        embeddable = [(sid, sym) for sid, sym in new_symbols_with_ids if sym.kind in ("function", "class", "method")]
        if embeddable:
            existing = conn.execute("SELECT COUNT(*) FROM embeddings").fetchone()[0]
            allowed, why = index_scope.embedding_allowance(len(embeddable), existing, _db_bytes(), limits)
            reasons.extend(why)
            embeddable = embeddable[:allowed]
        if embeddable:
            with phase(emitter, "embed") as info:
                try:
                    vectors = embed_symbols([s for _, s in embeddable], cfg)
                except EmbeddingsUnavailable as exc:
                    logger.warning("%s; indexed symbols and edges without embeddings (after installing the extra, run `gitscribe index --force`)", exc)
                    vectors = None
                if vectors is None:
                    info["symbols"] = 0
                    embeddable = []
                    vectors = []
                model_name = cfg.get("embedding", {}).get("model", MODEL_NAME)
                for (sid, _), vec in zip(embeddable, vectors, strict=True):
                    conn.execute(
                        """INSERT INTO embeddings (symbol_id, vector, model) VALUES (?, ?, ?)
                           ON CONFLICT(symbol_id) DO UPDATE SET vector = excluded.vector, model = excluded.model""",
                        (sid, vector_to_blob(vec), model_name),
                    )
                conn.commit()
                info["symbols"] = len(embeddable)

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

    with phase(emitter, "finalize"):
        _reresolve_unresolved_edges(conn)
        merkle.sync_file_hashes(conn, diff, current)
        merkle.record_run(conn, root_hash, files_changed=len(diff.touched), files_skipped=len(files) - len(diff.touched))
        _write_coverage(conn, scope, reasons)
    conn.close()

    return IndexRunResult(
        files_changed=len(diff.touched),
        files_skipped=len(files) - len(diff.touched),
        duration_s=time.perf_counter() - start,
        partial=bool(reasons),
        partial_reasons=reasons,
        files_deferred=len(deferred),
    )
