# Remaining plan: from "working CLI" to a comprehensive, shippable local-first service

Status as of this package. Ordered by dependency; every item has an exit gate. "Me" = buildable without your input.
"You" = needs your data, machine, accounts or a decision. Nothing below is estimated in time (phase.md convention).

## Where we are
Built and test-covered (186 tests ran green in a stand-in environment): index v3 (scoped resolution, file deps, atomic incremental runs),
call hierarchy, init profiles, doctor, hook chaining, tool manager, scanner network enforcement, never-send/purge/egress log,
prompt fencing, quality metrics + ratchet. NOT yet proven on the real toolchain (typer, langchain, real git hooks, real scanners,
Windows/macOS, ruff): that is step A.

## A. Prove it (blocks everything else) — You
| # | Task | Exit gate |
|---|---|---|
| A1 | Apply the patch; run full `pytest` on Python 3.13 + `ruff check`; fix what the CLI/langchain-dependent tests I could not run report (`test_cli_init`, `test_cli_security`, `test_init_profiles`, `test_config_trust`, push-based `test_hooks_real`) | suite green |
| A2 | CI green on linux/macOS/windows; set `SEMGREP_VERSION`, `OSV_SCANNER_VERSION`, (`BETTERLEAKS_GO_MODULE`/`_VERSION`); fix adapter mismatches the first real-scanner run reveals; resolve Windows xfails H9/H10 | CI matrix + `scanners` job green |
| A3 | `python scripts/quality_report.py --repo <pinned small/medium/large> --write`; record `--help` cold start, hook added latency, install size, peak RSS, `query` p50/p95 | baselines committed; `quality_thresholds.json` set from them |
| A4 | `gitscribe tools pin osv-scanner|betterleaks …` with the publisher's real URL + SHA-256 | `gitscribe tools verify` green |
| A5 | Set `@OWNER` in `.github/CODEOWNERS`; enable required code-owner review; place `instructions.md`/`security.md` under `docs/` | branch protection on |

## B. Decisions that need your data — You (I prepare the harness)
| Decision | Input needed | I provide |
|---|---|---|
| G0 table + scorecard: keep / extra / experimental / remove for merge-preview, the llama.cpp sandbox, the commit-msg hook, PR memory | usage evidence, real hook timings | scorecard template, hook-timing script, removal PR (deprecation path) once decided |
| Retrieval ablation: lexical vs ONNX embeddings (and whether `index.hybrid_search` becomes the default) | pinned repos + 20-50 labelled queries | ablation script (recall@k, MRR, latency, size per variant) |
| LangGraph keep-or-replace ADR | nothing | import-time/size profiler; ADR draft with numbers (Me) |
| Index limit defaults (`max_files`, `max_symbols`, `max_db_mb`, `max_embed_symbols`) | A3 baselines | derive defaults, set in schema with documented values |
| Risk calibration + verify precision/recall | a labelled PR set (JSONL formats in `src/gitscribe/quality.py`) | evaluators exist; calibrate `risk.*` weights/thresholds, fix them *before* measuring |

## C. Product features — Me (can start now, in this order)
| Batch | Work | Gate |
|---|---|---|
| C1 Impact | `gitscribe impact` / `graph --changed`: for each changed symbol, callers/dependents with confidence + file-level blast radius; `--json`, exit codes for CI; feed the same context into PR/review prompts | golden on fixture repos; precision unchanged |
| C2 Structural risk | `risk_classifier` consumes blast radius, fan-in/out, lint severity next to the LLM score, behind a documented config weight (default 0 until B calibrates it) | ablation: structural vs LLM-only on labelled set |
| C3 Config as one source | move the 10 undocumented schema fields and 13 scattered threshold numbers (`docs/p3/threshold_audit.json`) into `config_schema.py` with descriptions; generate a config reference + JSON Schema contract; drift check in CI | ratchet baseline shrinks to 0; contract drift test |
| C4 Lifecycle | `gitscribe uninstall` (restore hooks, remove alias, optional purge); N-1 -> N upgrade matrix tests (index schema, config, hook marker, tool lock); `gitscribe diag` (redacted bundle: versions, doctor, ledger summary, no code or keys) | clean-uninstall + upgrade tests green on 3 OS |
| C5 Egress transparency | ledger entries carry file/symbol IDs (never payloads); `--explain-egress` shows what each LLM feature will send before it does; per-feature enablement (security 3.2); spend budget + response cache for LLM calls | seeded-secret tests still pass; ledger reconciles with provider calls |
| C6 Retrieval | apply the B ablation outcome (hybrid default or not), ONNX parity spike, query `--explain` (why this hit), docs for `index.*` limits | recall@k >= baseline at lower size/latency |
| C7 Baseline mode + SARIF | confirm what exists (`validation/sarif.py`), add baseline file so legacy findings do not block, SARIF output validated against the schema | only if demand (phase.md); otherwise stays deferred |

## D. Release engineering — Me + You (P7)
Hash-locked dependencies and `uv.lock`; vulnerability, license and secret scans on every PR; the "protected paths changed without approval" CI check
(security.md 14); SBOM and signed release artifacts; install via `uv tool`/`pipx` plus Homebrew/Scoop as demand dictates; clean-VM
install -> `init` -> `index` -> `query` on each OS from the docs alone; docs set: quick start, command + config reference, CI recipes,
troubleshooting, privacy statement (what leaves the machine, when, and how to prove it with `gitscribe egress log`).
Gate (instructions.md 7): clean-machine install on all platforms, upgrade + uninstall tests, all security tests, contracts tagged.

## E. Go front door — gated by G0 (experimental until measured)
Only if G0 shows a trigger (hook latency over budget after the diet, Python install is the blocker, demand for AI-free `verify`, or a second maintainer).
Then: finish the daemon (cross-platform sockets/named pipes, real not passthrough), hook runtime in Go (P5a), `verify`/scanner runner + tool manager
parity (P5b: the tool-lock format in `core/tools.py` is the contract), optional read-only index path (P5c), worker provisioning (P6).
Each stage: parity gate on every fixture, stop-loss, AI-free commands must never spawn the Python worker.

## F. Deferred (P8) until a metric or user asks
MCP adapter, tree-sitter multi-language parsing (Python-only today), LSP enrichment, extra scanners, authenticated remote daemon, hosted-embedding tuning.

## "Done" for the service (maps to instructions.md section 7 gates)
1. Clean install works on linux/macOS/windows from the docs alone, no Python knowledge needed.
2. `init -> index -> query/graph/impact/verify -> generate` works with no LLM key (deterministic path) and with one.
3. Hooks can never wedge a push (failure matrix green); policy findings block only when configured.
4. All `security.md` tests green, including zero-egress with egress off and never-send repos.
5. Budgets met or revised with evidence (`--help` cold start, hook latency, install size, index time, query latency).
6. Quality thresholds set from baselines and enforced; threshold ratchet at zero.
7. Contracts (exit codes, `--json`, config schema, DB schemas, hook marker) versioned and drift-checked.

## Suggested order
A (you, now) -> C1 + C3 in parallel with B data collection -> C2 after calibration data -> C4 + C5 -> D -> decide E from G0 -> C6/C7 as evidence allows.
