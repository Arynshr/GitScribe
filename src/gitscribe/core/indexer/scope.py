"""Index scope and limits (Batch C, ADR 0009). Pure functions, stdlib only.

`index.include` / `index.exclude` choose which repo subtrees are indexed;
`index.max_*` bound the index size. A limit that is hit never truncates
silently: the run reports `partial` with the reason (see index_store.reindex).
All limits default to unset (None): defaults are set from measurements, not guesses.
"""

from __future__ import annotations

import fnmatch
import os
from dataclasses import dataclass, field

# Rough on-disk cost of one embedding row (384 float32 + SQLite overhead). Used
# only to turn a byte budget into a vector count before embedding.
EMBED_BYTES_PER_SYMBOL = 384 * 4 + 64


@dataclass(frozen=True)
class IndexScope:
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    @property
    def is_restricted(self) -> bool:
        return bool(self.include or self.exclude)


@dataclass(frozen=True)
class IndexLimits:
    max_files: int | None = None
    max_symbols: int | None = None
    max_db_bytes: int | None = None
    max_embed_symbols: int | None = None


@dataclass
class Coverage:
    """What the index covers, as stored by the last run."""

    status: str = "complete"  # "complete" | "partial"
    partial_reasons: list[str] = field(default_factory=list)
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)

    @property
    def is_partial(self) -> bool:
        return self.status == "partial"

    @property
    def is_scoped(self) -> bool:
        return bool(self.include or self.exclude)


def normalize(pattern: str) -> str:
    p = pattern.strip().replace("\\", "/")
    while p.startswith("./"):
        p = p[2:]
    return p.rstrip("/")


def from_config(cfg: dict) -> tuple[IndexScope, IndexLimits]:
    section = cfg.get("index") or {}
    scope = IndexScope(
        include=tuple(n for n in (normalize(p) for p in section.get("include", []) or []) if n),
        exclude=tuple(n for n in (normalize(p) for p in section.get("exclude", []) or []) if n),
    )
    max_db_mb = section.get("max_db_mb")
    limits = IndexLimits(
        max_files=section.get("max_files"),
        max_symbols=section.get("max_symbols"),
        max_db_bytes=int(max_db_mb * 1024 * 1024) if max_db_mb else None,
        max_embed_symbols=section.get("max_embed_symbols"),
    )
    return scope, limits


def relative_posix(file: str, repo_root: str) -> str:
    rel = os.path.relpath(os.path.abspath(file), os.path.abspath(repo_root))
    return rel.replace(os.sep, "/")


def _under(rel: str, prefix: str) -> bool:
    return rel == prefix or rel.startswith(prefix + "/")


def matches_pattern(rel: str, pattern: str) -> bool:
    """A directory/file prefix, or a glob (`*` also crosses `/`)."""
    if any(ch in pattern for ch in "*?["):
        return fnmatch.fnmatchcase(rel, pattern) or any(
            fnmatch.fnmatchcase("/".join(rel.split("/")[: i + 1]), pattern) for i in range(rel.count("/"))
        )
    return _under(rel, pattern)


def allows(file: str, repo_root: str, scope: IndexScope) -> bool:
    if not scope.is_restricted:
        return True
    rel = relative_posix(file, repo_root)
    if scope.include and not any(matches_pattern(rel, p) for p in scope.include):
        return False
    return not any(matches_pattern(rel, p) for p in scope.exclude)


def apply_file_cap(files: list[str], max_files: int | None) -> tuple[list[str], int]:
    """Keep the first `max_files` paths in sorted order (deterministic).
    Returns (kept, number dropped)."""
    ordered = sorted(files)
    if not max_files or len(ordered) <= max_files:
        return ordered, 0
    return ordered[:max_files], len(ordered) - max_files


def embedding_allowance(
    candidates: int,
    existing_embeddings: int,
    db_bytes: int,
    limits: IndexLimits,
) -> tuple[int, list[str]]:
    """How many of `candidates` may be embedded, and why fewer than all."""
    allowed, reasons = candidates, []
    if limits.max_embed_symbols is not None:
        room = max(0, limits.max_embed_symbols - existing_embeddings)
        if room < allowed:
            allowed = room
            reasons.append(f"max_embed_symbols ({limits.max_embed_symbols}): {candidates - allowed} symbol(s) not embedded")
    if limits.max_db_bytes is not None:
        room = max(0, (limits.max_db_bytes - db_bytes) // EMBED_BYTES_PER_SYMBOL)
        if room < allowed:
            reasons.append(
                f"max_db_mb ({limits.max_db_bytes / (1024 * 1024):g}): {allowed - room} symbol(s) not embedded"
            )
            allowed = room
    return allowed, reasons
