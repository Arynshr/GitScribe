# Batch B — trust foundation

The archive was prepared without a runnable environment. After integration into this checkout, the complete local Linux suite passed: **572 passed, 1 xfailed (H13), 0 failed**. The [harness report](../p1/harness_report.json) records 166 passed and 1 xfailed. The tests required running outside the workspace sandbox because a standalone `asyncio.to_thread()` call stalls inside that sandbox. CI and Windows are still unverified.

| PR | Change | Main files |
|---|---|---|
| 1 | Config trust (ADR 0006) | `core/config_trust.py`, `cli.load_config`, `validation/config.py`, `config.yaml`, `docs/contracts/user-config.example.yaml` |
| 2 | Egress gateway (ADR 0007) | `core/egress_gateway.py`, `core/llm_client.py`, `core/indexer/embedder.py`, `validation/sandbox.py`, `core/config_schema.py` (`egress:`) |
| 3 | State dir (ADR 0008) | `core/paths.py`, `core/memory.py`, `core/telemetry.py`, `core/indexer/index_store.py`, README |
| 4 | Exit-code split | `exit_codes.py` (10), `validation/cli.py`, `cli.py`, `validation/hook.py` (v4 guard, `INIT_HOOK_TEXTS`, in-place v3 upgrade), `hooks/*.sh`, `docs/contracts/exit-codes.md` |
| 5 | `core.proc` is the only subprocess caller | `core/proc.py` (`run`, `run_inherit`, `spawn`, `kill_tree`, `base_env`), 8 migrated modules, ratchet set emptied |

## Behaviour changes to expect
- Repo-level `llm.provider/base_url` etc. are ignored with a warning (set them user-level or `GITSCRIBE_TRUST_REPO_CONFIG=1`).
- Model downloads need consent; hooks/CI fall back to lexical search unless `GITSCRIBE_ALLOW_DOWNLOADS=1`.
- `GITSCRIBE_OFFLINE=1` blocks hosted LLM calls and downloads.
- State moved out of `Storage/`; the index must be rebuilt once (`gitscribe index --force`); PR memory is copied automatically.
- `verify` gate FAIL exits 10 (was 1); hooks block only on 10. `commit-msg` rejection exits 10. `init`-installed hooks now carry the fail-open guard (previously `exit 1` when `gitscribe` was missing and no time bound).
- `pre-merge-commit`: `merge-check` blocking (`block_on_risk`) now actually blocks; before, its exit status was ignored.
- `git` calls gained `--` separators (`merge`, `push`, `tag`, `check-ignore`).
- A `verify` run whose change resolver crashes exits 1 (infrastructure) and therefore no longer blocks a hook.
- Scanner runner output is size-capped while reading, not after; decoding is UTF-8 with replacement.

## Verified here
Stand-alone (no pydantic/pytest): `paths`, `config_trust`, `egress_gateway` (policy, consent, checksum, size cap, ledger, atomic write), `llm_client` guard/ledger with a stubbed langchain, `proc` (statuses, tree kill, output cap, env scrub, stdin), hook scripts against real git (block only on 10, fail-open on 1/2/127/124, v3 upgrade equals the new template, foreign content preserved), the `git` argument forms, `py_compile` on every changed file, YAML validity.

## Likely first failures when you run the suite
- Tests asserting `exit_code == 1` for a failed verify/blocked hook (updated: `test_verify_cli`, `test_cli_audit`); any others you have.
- Tests that patched `subprocess.run` in a migrated module (updated: `test_worktree`, `test_linter`); any in `tests/` I did not grep (`gitscribe.cli.subprocess`, `core.hooks.subprocess`).
- Tests that relied on `Storage/` or on the repo `config.yaml` setting `betterleaks_live_validation`/`validation.ai.*`.
- `tests/conftest.py` now sets `GITSCRIBE_STATE_DIR` and isolates user config for every test.
- ruff/format on new files (import order in `llm_client.py`, line length).
- `test_egress_gateway::test_llm_client_guards_and_logs_without_payload` assumes `langchain.chat_models.init_chat_model` is patchable (it is imported lazily).
- Windows: unverified (proc tree kill via `taskkill`, `taskkill`-based liveness in `test_proc`).

## Not done (deliberately)
Purge command, per-repo never-send list, ledger viewer, Go-side use of the new codes, scorecard decisions, `index:` limits (Batch C).
