# ADR 0001 — Lazy imports on the CLI path
Status: accepted (implemented). Hardline 6.
**Context.** `gitscribe.validation.cli` (the console-script entry) transitively loaded langchain, langchain_core, langgraph and numpy at import (found with `scripts/import_graph.py`).
**Options.** (a) function-local imports at CLI call sites — blocked by tests that patch `gitscribe.cli.<name>`; (b) cut at the leaves that own the heavy import. 
**Choice.** (b): `core/llm_client` imports langchain inside `build_chat_model`; `core/embedder` imports numpy inside the three vector helpers; both `build_*graph` functions import langgraph locally; module-level prompts/parsers in five modules become `core.lazy.Lazy` objects (same names, built on first use, support `|`, attribute access and `from m import NAME`).
**Guard.** `tests/harness/test_import_guard.py` (static + runtime) fails if any heavy package is reachable at import.
**Evidence.** Static reachability: 4 heavy packages before, 0 after. Wall-clock effect is NOT yet measured: record with `scripts/p0_profile.py` before/after.
**Reversal.** Revert the leaf edits; the guard test then documents the regression.
