# Batch D — hook chaining, tool manager, real-scanner CI, security gaps, quality evidence, index v3

Combined package: index v3 + call hierarchy + init/doctor (earlier), then Batches 1–5 below. Verification status is stated per item;
nothing here was run against real git hooks, real scanners, typer, langchain, Windows or macOS.

| Item | What | Files |
|---|---|---|
| D1 | Chain into foreign hooks (H13) | `validation/hook.py`, `cli.py` (`init`) |
| D2 | Tool manager: pinned, SHA-256-verified scanners; modes; offline install | `core/tools.py`, scanner adapters, `cli.py` (`tools`), `config_schema.py` (`tools.mode`) |
| D3 | Real-scanner harness + CI job; `network_required` enforced | `tests/harness/test_scanners_real.py`, `.github/workflows/ci.yml`, `validation/analysis/runner.py` |
| D4 | Never-send list, `purge`, `egress log/status`, prompt fencing, citation mapping, worktree under state dir, ref validation | `core/egress*.py`, `core/purge.py`, `core/analysis/rag.py`, `core/merge_preview/worktree.py`, `cli.py` |
| D5 | Quality evidence: metrics module, ground-truth resolution test, report script, threshold ratchet | `quality.py`, `scripts/quality_report.py`, `scripts/threshold_audit.py`, `docs/p3/*.json` |
| D6 | Repo hygiene | `AGENTS.md`, `.github/CODEOWNERS`, `docs/dev-commands.md` |

## Behaviour changes to review
1. Foreign hooks are chained by default (`chain=False` restores refusal). Tests changed: `tests/test_validation/test_hook.py`, `tests/harness/test_hooks_real.py`.
2. Offline refuses `network_required` scanners (semgrep with the default registry ruleset, osv-scanner).
3. New user-only config keys: `tools.mode`, `egress.never_send_repos`, `egress.never_send_globs`. `tests/harness/test_config_trust.py` asserts the larger `egress` default dict.
4. Review prompts carry a data-not-instruction notice and fenced data; findings for files outside the batch are dropped.
5. Merge-preview worktrees live under `<state dir>/worktrees`; refs are validated.
6. Resolver precision changes (see ADR 0010 "Measured"): unresolved instead of guessed for `self.x` not in the class chain, unrelated-receiver method names, calls to a function's own parameters/locals. Embedding/phase order change from the first package still applies.
7. `tests/harness/test_threshold_ratchet.py` is a new gate: it fails if undocumented threshold fields or out-of-schema threshold numbers *grow*.

## Evidence recorded (this machine, GitScribe `src/`)
See ADR 0010 "Measured". `python scripts/quality_report.py --repo <pinned repo> --write` produces `docs/p3/quality_report.json`; thresholds in `docs/p3/quality_thresholds.json` are all `null` until you set them from pinned-repo baselines (instructions.md section 6: fixed before measuring).

## Still open
Batch 0 on your side (run the suite; measure pinned repos); labelled PR set for risk and verify (evaluators exist, no data); pin real scanner artifacts; Windows xfails H9/H10; set `@OWNER` in CODEOWNERS and enable code-owner review; place `instructions.md`/`security.md` under `docs/` (AGENTS.md assumes it) and point §8.6 at `docs/dev-commands.md`; ruff lint and the full suite on the real toolchain.
