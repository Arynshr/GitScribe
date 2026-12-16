# GitScribe phase and decision gates

**Status:** New roadmap adopted on 2026-12-15. The previously cited
`phase.md` is unavailable. This document records current gates without
claiming to recover the earlier plan.

## P0 — Evidence hygiene and operational baseline

Complete or bound the full test suite; distinguish mocked, fixture, and real
evidence. Pin local benchmark commits and collect repeated process startup,
index, query, scanner, hook, RSS, and DB-size samples. Report unknowns as
not measurable with a reason, never as zero. Review local diagnostics against
[security.md](security.md) before making a privacy-compliance claim.

## P1 — Contract harness

Exercise real Git, files, SQLite, and installed scanner binaries on bounded
fixtures. Maintain the failure matrix for missing tools, timeouts, malformed
output, partial indexes, and hook upgrades.

## P2 — Dependency and startup diet

Measure import time, installation size, and hook latency before and after any
dependency move or cut. Keep optional capabilities behind extras when the base
installation has no demonstrated need for them.

## P3 — Quality pilot

Start only after P0 feature decisions. Label real call edges on pinned repos,
then compare retrieval variants, scanner contribution, and generated drafts.
Record precision, recall, false-positive burden, sample size, and labeler
independence. Synthetic ground truth cannot authorize shipping.

## P4 — Developer impact

Only after P3, run paired realistic tasks with non-author developers and
counterfactual tools. Measure correctness, completion, elapsed time, and edit
effort. Small samples support exploratory effect sizes, not market claims.

## G0 — Go front door

The optional Go binary was integrated by user direction before this gate had
measurements. It is not the default installed entry point. Compare Python
direct, Go passthrough, and Go daemon as separate modes; change the default
only after measured benefit, compatibility, and maintenance review.

## P5–P8 — Later product and release work

P5 covers only features retained by the scorecard. P6 covers lifecycle and
security completion. P7 is cross-platform release verification. P8 contains
deferred features that require user demand or measured need. Each phase needs
an explicit GO decision; completing a predecessor does not auto-authorize
the next.

## Feature decision rule

Before reviewing usage or performance results, record for each feature its
user task, product alignment, non-author usage evidence, dependency weight,
added latency, maintenance burden, and failure modes. Classify:

- **Keep:** core task with demonstrated value and acceptable measured cost.
- **Extra:** useful optional task whose cost should be paid only by adopters.
- **Experimental:** plausible value but missing independent demand or quality
  evidence; keep off by default and cap further work.
- **Remove:** duplicated or misaligned behavior after a documented reversible
  deprecation path. Missing demand evidence alone calls for demotion first.

The service scorecard applies this rule to the sandbox, merge preview,
PR memory, and commit-message hook before additional quality-evaluation spend.
