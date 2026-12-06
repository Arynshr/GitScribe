# P0 Inventory (static audit, rev 1)

Historical snapshot from before the integration. The unused validation AI
module and dependency were removed later; see ADR 0002 and
`docs/p0/after-prune.json` for the measured dependency reduction.

Source: `Gitreview-main.zip`, read-only static pass. **No runtime metrics yet** — environment lacked deps/network (Python 3.12 vs `requires-python >=3.13`). Numbers come only from `scripts/p0_profile.py`. Statuses: Present / Partial / Absent.

## 1. Unverified items from `phase.md`

| Item | Status | Evidence |
|---|---|---|
| Incremental indexing | Present | `core/indexer/merkle.py`, `file_hashes`, `index_runs`; rename-no-re-embed untested |
| SARIF | Present | `validation/sarif.py`, used in `validation/cli.py` |
| Baseline mode | Absent | no matches |
| Daemon / JSON-RPC worker | Absent | no matches |
| Tool manager (pinned versions + SHA-256) | Absent | only TOFU sha256 for llama.cpp models in `validation/sandbox.py`; scanners resolved from PATH |
| Keychain credentials | Absent | single `API_KEY` env var, written to `.env` by `init` |
| Multi-language parsing | Absent | `parser.py` globs `*.py` only |
| Egress gateway / redaction | Partial | `_redact` exists only in `validation/ai.py`; `core/llm_client.py` and `core/analysis/rag.py` send unredacted |
| Egress ledger | Absent | `core/telemetry.py` logs tokens/latency only |
| Spend budgets / generation cache | Absent | not found |
| Schema versioning | Absent | ad hoc `ensure_migrated` in `merkle.py`, `memory.py`; no `user_version` |
| Exit-code table | Absent | ~all `Exit(1)`, one each of 2 and 3 |
| `did-not-run` status | Partial | concept ("unavailable") in `analysis/models.py`; no such status string |
| Real-git tests | Partial | real `git init` only in `test_cli_init.py`; rest mocked |
| CI matrix | Absent | no workflow files in archive |

## 2. Deviations found (new, beyond `instructions.md` section 3)

| # | Finding | Rule | Sev | Phase |
|---|---|---|---|---|
| D1 | Hook `pre-push.sh` exits 1 if `gitscribe` missing and propagates verify exit status; no time bound | Hardline 4, security §9 | High | P3 (hook fix), measure P0 |
| D2 | `pyproject` package-data listed `hooks/pre-push`; files are `hooks/*.sh` → wheel shipped no hooks (confirmed by building the wheel; `gitscribe init` reads them at `cli.py:186`). **Fixed** (`hooks/*.sh`), guarded by `tests/harness/test_packaging.py` | Hardline 12 | Med | Done |
| D3 | `core/llm_client.py` takes `base_url`/provider from `config.yaml`, which lives in the repo (`config_locator` walks up to repo root) | security R3, §5 | High | P0 confirm, P3 fix |
| D4 | No egress gateway; two modules call providers/urllib directly (`llm_client`, `rag.py`) plus `sandbox.py` downloads | security §3 | High | P3 |
| D5 | `subprocess` used directly in ~16 modules, no shared wrapper | instructions §4 | Med | P2/P3 |
| D6 | `core/telemetry.py` `LOG_PATH = cwd/Storage/...`; index DB path also cwd-relative: state inside client repo | security R13, hardline 11 | Med | P0 confirm |
| D7 | **Fixed (ADR 0001).** Was: heavy imports at CLI load: `cli.py` imports `core.graph` (langgraph), `rag` (langchain_core), `index_store`; entry point is `validation.cli:app` which also imports `sandbox`, `analysis.registry` | Hardline 6 | High | P0 measure, P2 fix |
| D8 | Core deps included `sentence-transformers` and `pydantic-ai-slim`. **Static finding:** neither was on the import path (embedder already lazy; `validation/ai.py` has no importers). Both moved to extras (ADR 0002/0003). Remaining core: langchain, langchain-groq, langgraph, ruff. | Hardline 7 | High | Partly done |
| D9 | `requirements.txt` has a local `-e file:///home/...` path, CUDA wheels, no hashes; `uv.lock` present | Dependency rule | Med | P2 |
| D10 | Python version drift: `>=3.13`, ruff `target-version py311`, `.python-version` | Hardline 12 | Low | P2 |
| D11 | `init` writes `API_KEY` to `.env`; placeholder-as-absent not enforced in `llm_client` (only empty check) | R12 | Med | P0 confirm |
| D12 | Entry point lives in `validation/cli.py` and imports `sandbox` for side-effect registration | Layering | Low | P2 |

## 3. Draft scorecard (usage/metric cells filled by P0 runs; do not guess)

| Feature | Alignment | Dep weight | Latency | Maint. | Usage | Proposed label |
|---|---|---|---|---|---|---|
| Local embeddings (torch) | core | very high (suspected) | TBD | low | TBD | core → replace impl (ONNX spike) |
| LangGraph (core + validation graphs) | enabler | high | TBD | med | n/a | both graphs are near-linear; candidate for plain functions |
| `pydantic-ai-slim` | low | med | TBD | med | TBD | extra (with sandbox AI review) |
| llama.cpp sandbox + local AI review | low | large downloads | TBD | high | TBD | extra |
| Merge preview / resolver | low | LLM only | TBD | high | TBD | extra or experimental |
| Commit-message + `commit-msg` hook | adjacent | low | TBD | low | TBD | keep, hooks off by default |
| PR memory / branch-prefix retrieval | superseded? | low | TBD | low | TBD | decide in P3 evidence |
| `create-pr` | adjacent | low | TBD | low | TBD | keep optional |
| semgrep/osv/betterleaks adapters | core (verify) | external | TBD | med | TBD | keep; never bundled |

## 4. Required to close P0
1. Run `python scripts/p0_profile.py` in a clean 3.13 venv with the project installed; commit `docs/p0/baseline.json`.
2. Repeat on small/medium/large pinned repos for index time and DB size (script extension, next change).
3. Confirm D3, D6, D11 by dynamic check.
4. Run the four spikes; record go/no-go.
5. Human review of this file; then open P1.

## 5. P1 cross-reference
Defects H1–H13 found by the P1 harness are registered in `docs/p1/README.md`. They extend section 2 (D1 ↔ H6/H7, D3/D4 unchanged, D11 ↔ H11).
