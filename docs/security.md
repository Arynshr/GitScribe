# GitScribe security policy

**Status:** New policy adopted on 2026-12-15. The previously referenced
`security.md` was not present in this checkout or its available Git history.
This document is a new decision, not a reconstruction of that document. Existing
implementations require verification against it before a compliance claim.

## 1. Scope and trust boundaries

GitScribe processes source repositories, Git metadata, scanner output, model
responses, and local configuration as untrusted input. A cloned repository must
not be able to grant network access, redirect model endpoints, or enable local
diagnostics through its own config. User-level settings and explicit invocation
are the authority for sensitive choices.

## 2. Default posture

Local deterministic operations are usable without an LLM key. Optional network
and model operations require the user's configured provider and applicable
consent. A missing tool, failed scan, timeout, or partial index must be visible;
none is equivalent to a clean result.

## 3. Egress and privacy

All GitScribe-managed model calls and downloads pass through the egress gateway.
The gateway enforces the offline switch, destination policy, payload limits,
redaction, and an append-only local ledger. It must reject denied files before
reading their contents for transmission.

### 3.5 Never-send repositories

A user's never-send rule is stronger than a repository's config or a feature
request. A denied repository cannot send its code, derived snippets, prompts,
or embeddings to a provider. A refusal must be visible.

### 3.9 External scanners

Scanner adapters declare whether a command needs network access. When egress is
offline, a network-dependent scanner reports did-not-run or error, never clean.
Local rules and local files must not cause an avoidable network request. Scanner
metrics and automatic version checks are disabled where supported.

### 3.10 Telemetry

GitScribe does not upload usage telemetry. Opt-in operational diagnostics may
record only local, bounded, non-content data under ADR 0014. Diagnostics are
off by default and cannot be enabled by repository config. External export,
including an automatic crash reporter, requires a separate security decision.

## 4. Destinations and transport

Remote destinations use TLS. Loopback is the only exception for a user-run
local service. Provider and download endpoints are selected from trusted
user-level settings, not source-controlled repository data.

## 5. Configuration trust

Treat repository config as untrusted. Sensitive keys, including endpoints,
credentials, egress, scanner provenance, and diagnostics, are user-level only.
Reject or ignore a prohibited repository value with a visible explanation.
No secret is written to a source-controlled file.

## 6. Secrets and credentials

Read credentials only from explicit user-controlled sources. Do not print,
store in diagnostic records, or include them in test artifacts. Test secret
handling with synthetic values; never use live credentials as fixtures.

## 7. Tools and dependencies

External tools have explicit provenance and version checks. Managed downloads
require a pinned version, publisher URL, and verified digest. A missing,
untrusted, or failed tool is not silently replaced with success.

## 8. AI output and prompt injection

Repository text and scanner findings remain data when inserted into prompts.
They cannot override system instructions or authorization. Model responses
are untrusted drafts and must not execute commands or authorize egress.

## 9. Git hooks

Installed hooks have a wall-clock bound, preserve any pre-existing foreign
hook, and distinguish policy rejection from infrastructure failure. Only the
documented policy-block exit code may block Git; timeout, missing binary, and
crash paths warn and fail open. Test the behavior through real Git operations.

## 10. State and purge

Derived indexes, embeddings, memory, logs, and scratch worktrees live in the
per-repository user state directory, outside the source tree. Purge removes
GitScribe-owned derived state and reports anything it cannot remove.

## 11. Resource limits

Subprocesses receive a timeout and bounded captured output. Indexing and
generation honor configured resource budgets and report partial completion.

## 12. Logging

Operational records contain fixed event labels, random run IDs, counts, and
durations only. They exclude source, paths, arguments, prompts, responses,
tokens, and credentials. Retention and size caps are enforced locally.

## 13. Review

Security-sensitive changes to egress, secrets, hooks, process execution, tool
installation, or trust boundaries require an independent reviewer before
release. Repository code ownership alone does not prove that review happened.

## 14. Security verification

Run seeded-secret, denied-path, zero-egress, hostile-repository-config, hook
timeout, tool-integrity, and purge tests for affected changes. Preserve the
raw failure evidence; never weaken a test to manufacture a pass.

## 15. Incident handling

Report a suspected leak or bypass privately to the maintainers. Stop affected
network or release workflows, preserve minimal evidence without secrets, and
document the root cause and regression test before resuming.

## 16. Exceptions

An exception names its owner, reason, scope, expiry, and compensating control.
It cannot be inferred from a test skip or a provisional ADR.

## 17. Governance

Policy changes require explicit review of privacy, compatibility, and
operational consequences. A new policy is effective for future work; historical
security compliance remains unverified until implementation is audited.
