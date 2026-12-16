# 0010 — Index v3: scoped call resolution, file dependency graph, atomic incremental runs

Status: proposed · Phase: P3 · Touches: schema (`index.db` v3), `core/indexer/*`, `graph`, `index`, `init`, `doctor`

## Context
Call edges were resolved by bare name only, so `self.run()`, `module.run()` and `run()` were the same
edge and any common name stayed unresolved. Imports never resolved, so there was no file-level
dependency graph. Incremental runs re-hashed every file, re-resolved only *unresolved* edges (a resolved
edge went stale when a second symbol with the same name appeared) and committed in several steps, so a
crash could leave a half-written index. `graph` printed a flat list without paths or confidence.

## Decision
- **Resolution** is scoped and ordered (`self`/`cls`/`super` → same file → import binding → module alias →
  unique repo-wide name) and every resolved edge carries `confidence` (`exact` / `import` / `heuristic`).
  Names imported from external modules never fall back to a guess. Builtins and very common container
  methods are never guessed. Ambiguous stays unresolved.
- **`file_deps`** (file → file) is derived from import symbols through `modules.ModuleIndex`, which
  resolves only unambiguous matches. Exposed as `file_dependencies`, `file_dependents`, `import_cycles`.
- **Incremental**: stat signature (`size`, `mtime_ns`; never trusted within 2 s of the write) skips re-reading
  unchanged files; after a change only edges whose target name was added/removed, and edges of files that
  import a changed file, are re-resolved. All writes of a run are one transaction; parsing and embedding
  happen before it opens (so `embed` now precedes `link`).
- **Schema v3** adds `symbols.{doc,bases,bound_as,bind_to,import_level,imp_kind}`,
  `edges.{receiver,confidence}`, `file_hashes.{size,mtime_ns}`, table `file_deps`. A pre-v3 index is cleared
  on open and rebuilt by the next `gitscribe index` (derived data; embeddings are recomputed).
- **Public API** (additive): `call_tree`, `file_dependencies`, `file_dependents`, `import_cycles`,
  `match_indexed_file`, `resolution_stats`. `search()` and `blast_radius()` keep their signatures.
- **Retrieval**: lexical scoring is IDF- and field-weighted over name, class, docstring (≤200 chars) and path.
  Fusion with embeddings (`index.hybrid_search`) is opt-in until the ablation decides the default.
- **No new dependencies.** stdlib `ast` + SQLite only.

## Consequences
One full reindex after upgrade. Heuristic edges are visible (`~`) and filterable (`--min-confidence`).
Dynamic dispatch, `getattr`, star imports and decorators that rewrite call targets remain unresolved by design.

## Reversal condition
If `resolution_rate` on pinned real repos is not better than v2 at equal or lower index time, or the
stat fast path ever returns a stale hash in the harness, revert the affected part. Measure before changing
default thresholds or making `hybrid_search` the default.

## Measured (GitScribe `src/`, 84 files, no embeddings, one machine — scripts/quality_report.py)
- Full forced rebuild 0.45 s vs 0.34 s before (+30%); one-file change 19 ms vs 34 ms; unchanged re-run 2 ms vs 3 ms; DB 0.9 MB.
- 1,073 call edges resolve identically; **251 edges the old resolver created are no longer resolved**; 28 are new. A 22-edge random
  sample of the 251 were almost all false (`dict.get()` -> `ScannerRegistry.get`, `conn.execute()` -> `purge.execute`,
  `conn.commit()` -> `cli.commit`): they polluted blast radius. The raw "resolved" rate therefore *fell* (42.0% -> 32.8%) while
  precision rose; the synthetic ground-truth set (`tests/harness/test_quality_resolution.py`) holds precision 1.0 / recall 1.0.
- Not yet measured: precision on a real repo with hand-labelled edges, and large-repo build time. Treat the rate as a coverage
  figure, not a quality figure; the quality figure is precision against ground truth.
