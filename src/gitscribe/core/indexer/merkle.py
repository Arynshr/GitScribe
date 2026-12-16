"""Merkle-hashed incremental indexing.

File-level leaves only (v1 — per-symbol hashing is a documented follow-up,
not built now; see spec §2.1). All DB access here goes through
index_store's connection helper, not a private one — this module owns the
hashing/diffing algorithm, index_store.py owns persistence + the public API.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class HashDiff:
    changed: set[str] = field(default_factory=set)
    added: set[str] = field(default_factory=set)
    removed: set[str] = field(default_factory=set)

    @property
    def is_empty(self) -> bool:
        return not (self.changed or self.added or self.removed)

    @property
    def touched(self) -> set[str]:
        """Files that need re-parsing: changed + added (not removed)."""
        return self.changed | self.added


@dataclass
class IndexRunResult:
    files_changed: int
    files_skipped: int
    duration_s: float
    skipped_entirely: bool = False
    partial: bool = False
    partial_reasons: list[str] = field(default_factory=list)
    files_deferred: int = 0


def leaf_hash(path: str) -> str:
    """sha256 of a tracked file's raw bytes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def compute_leaf_hashes(paths: list[str]) -> dict[str, str]:
    return {p: leaf_hash(p) for p in paths}


# A file modified within this window of "now" is never trusted by its stat signature: a second
# edit in the same timestamp tick could keep size and mtime identical (git's "racy" rule).
RACY_WINDOW_NS = 2_000_000_000


def compute_leaf_hashes_cached(
    conn: sqlite3.Connection, paths: list[str]
) -> tuple[dict[str, str], dict[str, tuple[int | None, int | None]]]:
    """Leaf hashes, reading a file only when its (size, mtime_ns) differs from the stored
    signature. Returns (hashes, stat_updates); stat_updates holds the signatures that should
    be written back by sync_file_hashes (None, None = racy, hash again next time)."""
    stored = {
        r["path"]: (r["content_hash"], r["size"], r["mtime_ns"])
        for r in conn.execute("SELECT path, content_hash, size, mtime_ns FROM file_hashes")
    }
    now = time.time_ns()
    hashes: dict[str, str] = {}
    updates: dict[str, tuple[int | None, int | None]] = {}
    for path in paths:
        st = os.stat(path)
        prev = stored.get(path)
        if prev and prev[2] is not None and prev[1] == st.st_size and prev[2] == st.st_mtime_ns:
            hashes[path] = prev[0]
            continue
        hashes[path] = leaf_hash(path)
        racy = now - st.st_mtime_ns < RACY_WINDOW_NS
        sig = (None, None) if racy else (st.st_size, st.st_mtime_ns)
        if prev is None or (prev[1], prev[2]) != sig:
            updates[path] = sig
    return hashes, updates


def compute_root_hash(leaf_hashes: dict[str, str]) -> str:
    """sha256(sorted(f"{path}:{leaf_hash}" for all files)) — spec §2.2."""
    joined = "\n".join(sorted(f"{path}:{h}" for path, h in leaf_hashes.items()))
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def diff_against_stored(
    conn: sqlite3.Connection,
    current: dict[str, str],
    in_scope: Callable[[str], bool] | None = None,
) -> HashDiff:
    """Compare current leaf hashes against the file_hashes table.

    `in_scope` restricts which *stored* files can count as removed: a scoped
    reindex only sees a subset of the repo, so everything outside the scope
    must be left alone rather than treated as deleted.
    """
    rows = conn.execute("SELECT path, content_hash FROM file_hashes").fetchall()
    stored = {r["path"]: r["content_hash"] for r in rows if in_scope is None or in_scope(r["path"])}

    current_paths = set(current)
    stored_paths = set(stored)

    added = current_paths - stored_paths
    removed = stored_paths - current_paths
    changed = {p for p in current_paths & stored_paths if current[p] != stored[p]}

    return HashDiff(changed=changed, added=added, removed=removed)


def get_last_root_hash(conn: sqlite3.Connection) -> str | None:
    row = conn.execute(
        "SELECT root_hash FROM index_runs ORDER BY id DESC LIMIT 1"
    ).fetchone()
    return row["root_hash"] if row else None


def record_run(
    conn: sqlite3.Connection,
    root_hash: str,
    files_changed: int,
    files_skipped: int,
    commit: bool = True,
) -> None:
    conn.execute(
        "INSERT INTO index_runs (root_hash, files_changed, files_skipped) VALUES (?, ?, ?)",
        (root_hash, files_changed, files_skipped),
    )
    if commit:
        conn.commit()


def sync_file_hashes(
    conn: sqlite3.Connection,
    diff: HashDiff,
    current: dict[str, str],
    stat_updates: dict[str, tuple[int | None, int | None]] | None = None,
    commit: bool = True,
) -> None:
    """Persist file_hashes after a (partial or full) reindex."""
    stat_updates = stat_updates or {}
    for path in diff.removed:
        conn.execute("DELETE FROM file_hashes WHERE path = ?", (path,))
    for path in diff.touched:
        size, mtime = stat_updates.get(path, (None, None))
        conn.execute(
            """INSERT INTO file_hashes (path, content_hash, updated_at, size, mtime_ns)
               VALUES (?, ?, CURRENT_TIMESTAMP, ?, ?)
               ON CONFLICT(path) DO UPDATE SET
                 content_hash = excluded.content_hash,
                 updated_at = excluded.updated_at,
                 size = excluded.size,
                 mtime_ns = excluded.mtime_ns""",
            (path, current[path], size, mtime),
        )
    # unchanged content whose stat signature moved (touch, checkout): refresh so it is not re-read
    conn.executemany(
        "UPDATE file_hashes SET size = ?, mtime_ns = ? WHERE path = ?",
        [(sz, mt, p) for p, (sz, mt) in stat_updates.items() if p not in diff.touched],
    )
    if commit:
        conn.commit()


_V3_COLUMNS = {
    "symbols": [
        ("doc", "TEXT"),
        ("bases", "TEXT"),
        ("bound_as", "TEXT"),
        ("bind_to", "TEXT"),
        ("import_level", "INTEGER NOT NULL DEFAULT 0"),
        ("imp_kind", "TEXT"),
    ],
    "edges": [("receiver", "TEXT NOT NULL DEFAULT ''"), ("confidence", "TEXT")],
    "file_hashes": [("size", "INTEGER"), ("mtime_ns", "INTEGER")],
}


def ensure_migrated(conn: sqlite3.Connection) -> None:
    """Idempotent migration for DBs built by older versions.

    CREATE TABLE IF NOT EXISTS in schema.sql handles new tables, but cannot add a column to an
    existing table; that is done here. A DB older than v3 holds symbols without the data the new
    resolver needs, and the index is derived and rebuildable, so it is cleared and the next
    `gitscribe index` rebuilds it (embeddings included).
    """
    cols = {row[1] for row in conn.execute("PRAGMA table_info(symbols)")}
    if "file_hash" not in cols:
        conn.execute("ALTER TABLE symbols ADD COLUMN file_hash TEXT")
        cols.add("file_hash")
    legacy = "bases" not in cols
    for table, additions in _V3_COLUMNS.items():
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, decl in additions:
            if name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
    if legacy:
        conn.execute("DELETE FROM symbols")  # cascades to edges and embeddings
        conn.execute("DELETE FROM file_hashes")
        conn.execute("DELETE FROM file_deps")
        conn.execute("DELETE FROM index_runs")
    conn.commit()
