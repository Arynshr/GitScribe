# ADR 0009 — Index scope/limits and the settings surface (accepted, implemented in Batch C)
**Context.** Large repos need a bounded index; teams need commit/review/scanner policy without forking the code; users edit YAML by hand.
**Choice.**
- `index:` (include, exclude, max_files, max_symbols, max_db_mb, max_embed_symbols), all unset by default (no invented numbers; set from measurements). Pure logic in `core/indexer/scope.py`. A hit limit yields `partial` with reasons (never silent), a `partial:` root hash, and `index_meta` rows (status, reasons, include, exclude). Deferred files are not hashed (retried next run). Embedding limits are carried forward until `--force`. Index schema v1 -> v2: additive `index_meta` table, created on open; an older GitScribe refuses v2.
- `commit_message:` drives the hook, validator, generator prompt and version bump; defaults reproduce the previous pattern and prompt exactly (tested).
- `review.ignore` (paths, rules); `S*` findings are never hidden (rules rejected with a warning, paths do not apply to them). `verify` is untouched.
- `validation.deterministic.scanners`: optional scanners only (ruff, semgrep, osv-scanner); disabled ones appear in scanner health, not as errors or clean results. Betterleaks and the path check stay mandatory.
- `gitscribe config` list/get/set/unset/explain/validate/path. Writes only the user-level file (PyYAML cannot preserve comments, and a repo config.yaml is team-owned). Values are YAML-parsed then validated by the pydantic schema before anything is written.
**Not done.** Per-file `ignore` for symbols; hosted-embedding adapters; a feature-lifecycle label per key; writing repo-level config; a ledger viewer.
**Reversal.** The `index:` section and `scope.py` can be removed without touching stored data (ignore the extra table).
