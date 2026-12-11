# P1 — Real-world harness (runbook + defect register)

Implements `phase.md` P1. Tests live in `tests/harness/`; they use real `git`, real `ruff`, real SQLite and real files. LLMs and embedding models are never called (embedder replaced by a spy). No harness code writes outside its tmp dir.

## Run
| Purpose | Command |
|---|---|
| Install | `python -m pip install -e ".[dev]"` |
| Harness + report | `python scripts/harness_report.py` → `docs/p1/harness_report.json` |
| Record golden baselines (first run, or after an approved change) | `python scripts/harness_report.py --update-golden`, then commit `tests/harness/golden/` |
| Existing suite | `python -m pytest -q --ignore=tests/harness` |
| Profile (P0) | `python scripts/p0_profile.py` |

Golden baselines are recorded under `tests/harness/golden/`. Never hand-edit golden or report files.

## Corpus (`tests/harness/fixtures.py`, stdlib only)
basic, no_origin, detached, shallow, shallow_multi, crlf, binary, symlink, submodule, worktree, monorepo, empty, nonutf8_path (Linux), spaces_path, latin1_content. Hermetic: no user/system git config, fixed identities and dates, no network. Unavailable-on-platform fixtures skip with a reason.

## Coverage
| Module | Covers |
|---|---|
| `test_git_fixtures.py` | diff scope + commit list per fixture, typed error on unusable ranges, staged/working scopes, `--` path separation, ignore filtering |
| `test_index_real.py` | symbol + edge counts, no mis-resolution of ambiguous names, skip-when-unchanged, incremental, rename (no repo-wide re-embed), crash-mid-index recovery, empty repo |
| `test_hooks_real.py` | installer vs foreign hooks, idempotence, uninstall, real `git push` through the hook (POSIX) |
| `test_scanner_faults.py` | crash, hang, missing binary, oversized/malformed/truncated output, env scrub, real ruff |
| `test_llm_faults.py` | 429/timeout/bad-output classification and retry routing terminating in fallback, placeholder key |

## Defect register
Fixed items now have plain (non-xfail) regression tests and were verified against real git/files. Still `known_defect` + `xfail`: H9, H10 (Windows runner, unconfirmed) and H13 (hook chaining). XPASS = fixed → delete the xfail.
Status "confirmed" = reproduced against real git/files with the code in the archive during this pass (outside pytest, which was unavailable in the authoring sandbox). "expected" = derived from code reading, unconfirmed.

| ID | Defect | Rule | Status | Fix phase |
|---|---|---|---|---|
| H1 | `extract_files_changed` mangles paths with spaces (`my file.py` → `file.py`) | correctness | **fixed (P3)** | P3 |
| H2 | `_run_git` strict text decode: non-UTF-8 diff content raises `UnicodeDecodeError`, not `GitCommandError` | hardline 4/5 | **fixed (P3)** | P3 |
| H3 | git-quoted non-UTF-8 paths returned with quotes/escapes | correctness | **fixed (P3)** | P3 |
| H4 | `reindex` calls `parse_file` directly: one `SyntaxError` aborts indexing (`parse_repo` handles it, `reindex` doesn't) | degrade, don't fail | **fixed (P3)** | P3 |
| H5 | non-UTF-8 `.py` file crashes indexing | degrade, don't fail | **fixed (P3)** | P3 |
| H6 | pre-push hook exits 1 when `gitscribe` is not on PATH | hardline 4, security §9 | **fixed (P3)** | P3 |
| H7 | hook has no wall-clock bound; hung tool wedges push | hardline 4, security §9 | **fixed (P3)** | P3 |
| H8 | installer hardcodes `<root>/.git/hooks`; `NotADirectoryError` in worktrees/submodules | security R5 | **fixed (P3)** | P3 |
| H9 | runner uses `os.getpgid`/`killpg` (POSIX-only) | portability | **code fixed, Windows unverified** (new-process-group + `taskkill /T /F`); POSIX behaviour checked locally; keep xfail until a Windows run | P2 |
| H10 | runner env is PATH-only; no `SYSTEMROOT` on Windows | portability | **code fixed, Windows unverified** (allow-listed `SYSTEMROOT`, `SYSTEMDRIVE`, `PATHEXT`, `TEMP`, `TMP`, `COMSPEC`); keep xfail until a Windows run | P2 |
| H11 | `.env.example` placeholder accepted as a real API key | security R12 | **fixed (P3)** | P0/P3 |
| H12 | `base`/`head` interpolated into `base...head`: `--output=x` ref is parsed by git as an option and writes a file | security R2 | **fixed (P3)** | P3 (high) |
| H13 | installer refuses (does not chain) a foreign hook | security R5 | confirmed | P3 |

Not a defect, worth knowing: with `shallow_multi`, `git log origin/main..HEAD` succeeds and returns unrelated commits while the diff fails; the commit list is untrustworthy on shallow clones.

## Verified invariants (confirmed by the same manual pass)
Diff scope matches expectation on basic/detached/crlf/binary/symlink/submodule/worktree/monorepo; no_origin/shallow/empty raise `GitCommandError`; incremental reindex touches only the changed file; rename re-embeds only the renamed file; mid-index crash recovers to 5/5 symbols and embeddings with no duplicates; ambiguous cross-package calls stay unresolved.

## Not done / limits of this pass
- Local full pytest, harness report, and golden baselines are complete. The 3-OS CI run has not yet been observed, so P1 exit is not claimed.
- H9/H10 have a code fix, but no Windows run has verified it; their tests remain `xfail` there.
- Real-scanner coverage is ruff only; semgrep/osv-scanner/betterleaks need their binaries in CI (P2/P3 tool manager).
- LLM provider faults are covered at the router level; a recorded/replayed provider layer waits for the egress gateway (P3).
- No `verify` gate-decision goldens yet: needs the policy engine exercised on fixtures; add once baselines exist.
- CI actions are tag-pinned, not SHA-pinned; pin before release (security §15).
