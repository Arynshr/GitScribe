# ADR 0014 — Local operational diagnostics (provisional)

**Status:** accepted against the new project policies adopted on 2026-12-15;
historical compliance remains unverified.

**Context.** GitScribe needs operational evidence for its feature scorecard. The
repository referenced an unavailable earlier `security.md` and `instructions.md`.
New documents at `docs/security.md` and `docs/instructions.md` establish the
current policy, including no uploaded telemetry and content-free local logs.
This ADR records the narrower decision implemented here; it does not certify
compliance with the unavailable historical documents.

**Decision.** `diagnostics` means opt-in, local diagnostic records, not outbound
telemetry. Records contain only a schema version, random run ID, time, fixed
command/outcome labels, duration, and allowlisted counts. They contain no code,
paths, arguments, prompts, provider responses, or secrets. There is no network
exporter. `diagnostics.enabled` defaults to false and a repository config cannot
enable it. The egress ledger remains independent and its schema is unchanged.

**Storage and lifecycle.** Records live in `logs/operations.jsonl` under the
per-repo state directory (ADR 0008). POSIX directories are `0700` and files
`0600`; Windows uses the inherited per-user ACL. The total size cap and retention
period are `diagnostics.max_bytes` and `diagnostics.retention_days` in the config
schema (defaults 3,000,000 bytes and 30 days). Old records are removed on the next
write; a dormant repository has no background cleanup. `gitscribe purge` removes
the logs directory, including rotated records. Invalid input and write errors
return failure without affecting the user operation.

**Hook and measurement boundary.** The normal Git hook path does not import or
write diagnostics. Hook added latency is measured by an external harness wrapper
around a local Git operation, with and without the hook. CI VM timing is reported
but not gated. Cache state, process mode, OS, and Python version accompany
operational reports. The Go front door is optional passthrough or daemon mode in
this checkout; each mode requires a separate baseline.

**Review gate.** Audit implementation against the new policies before claiming
full security compliance. Diagnostics remain off by default. A future decision
to export records or change the egress ledger requires its own review.
