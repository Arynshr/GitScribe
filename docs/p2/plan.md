# P2 — Diet plan (status: steps 1–4, 7 partially implemented; see below)

Per `instructions.md` §8.1/§8.3 this needs approval before code: it touches >2 modules and changes dependencies. Per `phase.md` rule 1, no cut ships without a before/after number, so step 0 is mandatory.

## Step 0 — Baseline (blocking)
The current development-environment profile is in `docs/p0/baseline.json`, and harness goldens are recorded. A clean base-install profile and quality comparison remain before making footprint or parity claims.

## Done
- D2: wheel shipped no hook scripts (`hooks/pre-push` matched nothing; `init` reads `hooks/*.sh`). Fixed to `hooks/*.sh`; verified by building the wheel before/after; guarded by `tests/harness/test_packaging.py`.

## Proposed steps (each its own PR, each re-measured)
| # | Change | Modules | Ask-first item | Evidence needed | Rollback |
|---|---|---|---|---|---|
| 1 | Lazy-import heavy modules inside command functions (`core.graph`/langgraph, `analysis.rag`/langchain, `sandbox`); keep `--help` free of them | `cli.py`, `validation/cli.py`, 2–3 core modules | none (no dep change) | `--help` and per-command cold start before/after; `-X importtime` top offenders | revert PR |
| 2 | Add a test asserting `import gitscribe.validation.cli` does not import torch, langchain, langgraph, pydantic_ai | tests | none | import-guard test green | — |
| 3 | Remove the unused validation AI implementation and dependency | `pyproject`, `validation/ai.py` | dependency | all-extras install size and live review regression tests | restore if a real command path needs it |
| 4 | Move the local encoder to an optional extra; preserve lexical search without it | `pyproject`, `embedder.py`, `index_store.search` | dependency + ADR | install size, cold start, query quality ablation | revert |
| 5 | Replace the old encoder with quantized ONNX Runtime | `embedder.py`, dependencies | model verification | retrieval ablation on pinned repos | revert |
| 6 | LangGraph keep/replace decision | ADR only | **ADR** | import time + graph shape (both graphs near-linear) | — |
| 7 | Fix `requirements.txt` (local `-e file:///` path, CUDA wheels, no hashes); align Python target (`>=3.13` vs ruff `py311` vs `.python-version`) | config | **lint/threshold change** (ruff target changes `UP` autofix results) | ruff diff reviewed | revert |

## Out of scope here
Hook/egress/option-injection fixes (H6–H8, H12, D3/D4) are P3 per `phase.md`, but H12 (option injection) is a security defect with a reproduced exploit; recommend pulling it forward as its own reviewed PR (second reviewer required: git handling).

## Decisions needed from you
1. Approve steps 1–2 (no dependency changes) to start immediately after Step 0 data exists?
2. Approve opening ADRs for steps 3, 4, 6?
3. Pull H12 forward ahead of P3?

## Status update
| Step | State |
|---|---|
| 1 lazy imports | **done** (ADR 0001): heavy packages reachable at CLI import 4 → 0 (static). Wall-clock not measured. |
| 2 import-guard test | **done** (`tests/harness/test_import_guard.py`, static + runtime) |
| 3 unused validation AI stack | **removed** (ADR 0002; sandboxed review uses `core/analysis/rag.py`) |
| 4 optional local embeddings + lexical fallback | **done** (ADR 0003) |
| 5 ONNX Runtime backend | **implemented**; real inference smoke passed, retrieval quality comparison still open |
| 6 LangGraph | **decided provisionally** (ADR 0004): keep, lazy |
| 7 requirements/py target | partial: `requirements.txt` now exports portable base runtime dependencies; ruff `py311` vs `>=3.13` remains open |
P2 exit ("budgets met or revised with evidence") is **not** claimed: the current
development-environment profiles exist, but retrieval-quality ablation and a
clean before/after base-install comparison remain open.
