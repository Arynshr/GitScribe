# ADR 0004 — LangGraph: keep for now, import lazily
Status: accepted (provisional).
**Context.** Both graphs are near-linear (core: diff→summarize→validate→risk→retrieve→generate with a bounded retry loop; validation: resolve→plan→execute→correlate→policy). Replacement by plain functions is plausible.
**Choice.** Keep; import inside the `build_*graph` functions (ADR 0001). Cost is now paid only by commands that run a graph.
**Reversal condition (to replace).** After P0 profiling, if langgraph accounts for a meaningful share of the cold start of graph-running commands or of install size, replace with a typed state + functions; the P1 harness golden outputs are the parity gate.
