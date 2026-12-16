# GitScribe engineering instructions

**Status:** New project policy adopted on 2026-12-15. The previously cited
`instructions.md` is unavailable; this text does not claim to reproduce it.
Follow [AGENTS.md](../AGENTS.md) for the engineering workflow and instruction
precedence, and [security.md](security.md) for security boundaries.

## 1. Product contract

GitScribe is a local-first Python CLI. The Go front door is optional and
experimental until gate G0 has measured evidence. Deterministic commands must
work without an LLM key; optional services must disclose unavailable tools
and partial results.

## 2. Compatibility

Preserve documented CLI flags, exit codes, JSON output, config semantics, index
schema upgrades, and installed-hook behavior unless a reviewed migration is
approved. Additive fields are preferred to breaking changes.

## 3. Requirements discipline

Challenge duplicate or speculative features. Establish the user task,
acceptance criteria, and a counterfactual before committing to a new service.
Do not infer adoption from maintainer use.

## 4. Engineering hardlines

- Use the shared process wrapper for subprocesses: argv arrays, explicit
  timeouts, bounded output, and tree cancellation.
- A scanner that failed, timed out, or did not run cannot yield a clean pass.
- Keep costly imports lazy; measure startup and installed footprint before
  moving dependencies into the base install.
- Optional embeddings degrade to lexical search without a model download.
- Centralize user-visible config in the schema and document defaults.
- Make resource limits and partial outcomes visible.

## 5. Tests and fixtures

Label evidence as mocked, fixture with real components, or real external
integration. Hermetic tests may replace Git, scanners, models, or network;
their result does not prove the replaced component. Real-tool tests name the
binary and version, run with a deadline, and skip only when absence is an
accepted outcome. CI-required tools must fail when missing.

## 6. Measurement and quality

Pin repository commits and record environment, tool versions, sample count,
failures, and cache state. Fix decision rules before inspecting results.
Report distributions and variance; a single run is not a latency baseline.
Synthetic labels verify an evaluator or harness, not product quality or a
shipping decision. Human-reviewed real examples are required for quality
claims, and non-author task evidence for impact claims.

## 7. Release gates

Before release, verify clean installation on supported platforms, documented
`init → index → query/graph → verify → generate` paths, hook bounds, security
regressions, resource budgets, versioned contracts, upgrade and uninstall
behavior, and the final diff. Mark any unrun gate explicitly; do not state
that the release is ready while a required gate is unknown.

## 8. Development workflow

Make bounded changes, use regression tests for behavior changes, run targeted
checks and then the relevant full suite, and inspect the diff. Do not overwrite
unrelated working-tree changes or edit generated results by hand.

### 8.6 Commands

Use [dev-commands.md](dev-commands.md), checked against `pyproject.toml`
and CI, for current local build, lint, test, and profile commands.

## 9. Review and evidence

Security-sensitive work follows [security.md](security.md) §13. Every review
separates observations from inference, reports exact checks and failures, and
records the least risky rollback. A reviewer must not treat author-provided
labels or metrics as independent validation.
