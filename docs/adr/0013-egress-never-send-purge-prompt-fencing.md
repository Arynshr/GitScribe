# 0013 — Never-send list, purge, ledger viewer, prompt data fencing, worktree under the state dir

Status: proposed · Phase: P3 · Touches: `core/egress_gateway.py`, `core/egress.py`, `core/purge.py` (new), `core/analysis/rag.py`,
`core/merge_preview/worktree.py`, `core/config_schema.py` (`egress.never_send_*`), `gitscribe purge`, `gitscribe egress`

## Context
security.md required a per-repo never-send list (3.5), a purge that leaves no derived data (10), a way to read the egress
ledger, delimited-data prompts and mapped model citations (8), the merge-preview worktree under the state dir (R8) and
validated refs (R2). None of these existed: the ledger had no reader, `purge` did not exist, review prompts placed diffs and
file names in unmarked text, a finding for any file name the model emitted was stored, the worktree lived in the system temp
dir, and `read_blob`/`merge_base`/`disposable_worktree` passed caller refs to git unvalidated.

## Decision
- `egress.never_send_repos` (a directory covers everything beneath it) makes `guard_llm_call` refuse every hosted-model call for
  that repository before a provider is touched; loopback endpoints are exempt (the data stays on the machine).
  `egress.never_send_globs` extends the deny-list; path patterns such as `secrets/*` match any trailing sub-path.
  Both are USER-level only (`egress` is already a user-only key): a repo cannot set, widen or clear them.
- `gitscribe purge [--all] [--include-tools] [--include-models] [--dry-run] [--yes]` removes index, call graph, embeddings, PR memory,
  logs, scratch worktrees and the egress ledger. Only paths inside GitScribe's own directories are touched; a symlink is removed
  as a link; a user-chosen `GITSCRIBE_STATE_DIR` only loses GitScribe's own file names. The repository is never modified; the old
  in-repo `Storage/` is reported, not deleted. Non-interactive use requires `--yes`.
- `gitscribe egress status|log` read the existing ledger (destination, size, time, status; never payload text).
- Review prompts now say that the repository text is data, never instruction, and wrap diffs, context and file names in a fence
  whose marker look-alikes are defanged. Findings naming a file outside the reviewed batch are dropped and counted (count only
  is logged).
- The merge-preview worktree is created under `<state dir>/worktrees`; refs given to the worktree helpers go through `_validate_ref`.

## Consequences
The review prompt text changed (no test pinned it). A never-send repo makes LLM features fail with a clear error instead of
sending. `purge --all` removes every repository's PR memory, which cannot be rebuilt.

## Reversal condition
If prompt fencing measurably lowers review quality on the labelled set (Batch 5 harness), keep the findings filter and the notice
and revisit the fence shape, not the data-is-not-instruction rule.
