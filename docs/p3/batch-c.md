# Batch C — scope, limits and the settings surface

The archive was prepared without pytest, pydantic or typer. After integration, the complete local Linux suite passed: **614 passed, 1 xfailed (H13), 0 failed**. The [harness report](../p1/harness_report.json) records 207 passed and 1 xfailed. The first run exposed a `config set` parsing failure for negative values; it was fixed so schema validation reports the error. A regression test now covers the scanner allow-list's mandatory checks. Tests requiring `asyncio.to_thread()` ran outside the workspace sandbox, where that primitive works. CI and Windows remain unverified.

| Item | What | Files |
|---|---|---|
| C1 | `index:` include/exclude/limits, partial reporting, `index_meta` (schema v2), coverage notes in `query`/`graph` | `core/indexer/scope.py`, `index_store.py`, `merkle.py`, `schema.sql`, `core/config_schema.py`, `cli.py` |
| C2 | `commit_message:` types/scopes/require_scope/max_subject_length | `core/hooks.py`, `core/commit_message.py`, `cli.py` |
| C3 | `review.ignore` paths/rules (never hides `S*`) | `core/analysis/review_ignore.py`, `cli.py` |
| C4 | `validation.deterministic.scanners` allow-list (ruff/semgrep/osv-scanner) | `core/config_schema.py`, `validation/deterministic.py`, `validation/graph.py` |
| C5 | `gitscribe config` list/get/set/unset/explain/validate/path | `config_cmd.py`, `core/config_view.py`, `core/config_trust.py` (`is_user_only`) |

## Behaviour changes
- `gitscribe index` / `--json` stats gain `partial`, `partial_reasons`, `files_deferred` (additive). `query`/`graph` print a coverage note on stderr; their JSON stdout is unchanged.
- Index schema version 2 (additive table). A v1 index opens and upgrades; an older GitScribe refuses a v2 index.
- Defaults reproduce previous behaviour: commit regex and generation prompt are byte-identical with no `commit_message:` (tested); all `index:` limits unset.
- `gitscribe lint` now reads config when one exists (for `review.ignore`); with none it behaves as before.
- Commit messages: `bump_for_commit` takes the allowed types into account.
- `git`-visible effects: none.

## Verified during archive preparation (stand-alone, with a minimal pydantic stand-in)
`scope.py`; `reindex` end to end on a real temp repo (scope narrowing drops data, `max_files`, `max_symbols` with deferred files retried, embedding caps carried until `--force`, byte budget, `--path` runs keep earlier reasons, v1 -> v2 upgrade); a bug this found and fixed (deferred files kept their stored hash, so an unchanged file was never retried); commit policy parity with the original regex and prompt; `review_ignore`; `config_view` pure logic; 27 new tests pass in that harness.

## Integration checks and remaining limits
- The new config command, schema, index scope, commit policy and review ignore tests pass with the installed dependencies.
- The scanner allow-list planner test confirms that Betterleaks and the path check remain mandatory, while omitted optional scanners are reported as disabled.
- Ruff checks pass for the new Batch C modules and harness tests. A repository-wide lint cleanup remains separate from this batch.
- Windows and CI have not been run for Batch C.

## Decisions to review
- `max_files` keeps the first N files **by path** (deterministic, but biased to early paths). Prefer `include` for real scoping.
- Embedding limits stay reported until `--force`, even if you raise the limit (so a plain run never claims completeness it cannot know).
- `config set` writes only the user-level file; comments in it are not preserved.
- `review.ignore.paths` does not hide `S*` findings; use `# noqa: S###` or ruff `per-file-ignores`.
- No defaults for limits: set them from your Batch A measurements (`gitscribe index --json`).
