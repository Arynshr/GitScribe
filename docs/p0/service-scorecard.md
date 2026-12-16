# P0 service scorecard — evidence collection

## Evidence labels

Every result in this scorecard must say which boundary it exercises:

| Tier | Meaning | Current examples |
|---|---|---|
| Mocked | A dependency is replaced; proves only GitScribe's behavior around the replacement | LLM responses and many scanner/runner tests |
| Fixture | Real Git, files, SQLite, parser, or scanner command on a controlled local example | Index harness, real-Git hook tests, locally installed scanner tests |
| Real repository | A pinned, clean repository and declared toolchain, with all failures retained | Three pinned Git archives in the operational baseline |

The 85-file sample below is a single fixture-scale operational observation, not
edge precision, recall, adoption, or impact. The review's reported 32.53% call
resolution is a fraction of stored call edges with targets; external and dynamic
calls are included in the denominator. It cannot be converted into false-positive
or false-negative rates without labeled real call sites. The referenced 259-pass
partial suite and its source report are not present in this checkout, so that
count is not treated as an independently verified full-suite result.

No keep/remove decision is made from author-only usage or a single machine's
timings. Record the pinned repository commit, OS, Python and tool versions, cache
state, number of runs, successes/failures, and paired no-feature baseline before
reviewing each row. The first run is a baseline, not a pass threshold.

| Service | User task | Operational evidence | Usage evidence | Decision |
|---|---|---|---|---|
| Index and query (lexical, optional ONNX) | Find relevant code | Three pinned archives; 10 index and 10 raw-query runs each; details below | Distinct non-author users and task completion: not measured | Keep as core infrastructure provisionally; quality unproved |
| Verify (Ruff, Semgrep, OSV, Betterleaks) | Find and gate defects | 10 offline fixture runs each except OSV; Semgrep timed out 3/10 | Findings acted on, false-alarm reports: not measured | REVISE scanner reliability before treating as a reliable gate |
| PR generation and PR memory | Draft an accurate PR | Provider model cost and end-to-end generation: not measured offline | Draft acceptance and edits: not measured | PR memory: experimental; see decision review |
| Commit message and hook | Draft or validate a commit | 10 paired Git commits; median added 385.79 ms | Adoption beyond author: not measured | Hook: experimental; default-on mismatch |
| Review and local sandbox | Explain code defects | Model stage and tokens: not measured offline | Accepted findings and corrections: not measured | Sandbox: experimental, explicit flag |
| Merge preview | Resolve conflicts | End-to-end/model time: not measured offline | Resolutions accepted and tested: not measured | Experimental; alias installed by standard init |
| Go front door | Launch Python services | 10 paired --help launches: Python p50 405.18 ms, Go passthrough p50 423.62 ms | Install and support friction: not measured | Keep optional; no default cutover |

## Measurement protocol

- Run in a clean Python 3.13 environment on GitScribe and pinned small/medium/large Python repositories; publish commit IDs and versions. Existing `docs/p0/baseline.json` is a development-environment profile, not a clean install or cross-platform baseline.
- Use `scripts/p0_profile.py` for process startup and import footprint; `scripts/quality_report.py` for index size/time/RSS and externally captured latency samples. Report cache state as `process-cold`, `os-warm`, `model-warm`, or `unknown`. A new process does not imply a cold OS page cache.
- Time hooks outside the hook process with a local Git fixture, both without and with the installed hook, using the same operation and repeated paired runs. Do not add metric writes to hook code. Record p50/p95 and failure count; CI timing is informational.
- The Go package exists in the checkout and is optional. Its normal commands pass through to Python; daemon mode is separate. Do not attribute Python worker time to Go-native functionality or compare different modes as one baseline.
- Collect usage evidence from consenting non-author testers or issue/support records; local diagnostics stay on their machines unless a user explicitly shares a redacted aggregate. No scorecard decision may infer adoption from this repository's maintainer alone.

## Exit gate

The operational baseline and feature decisions are recorded below. Independent
usage and quality labels are still missing. P3 quality work is held until the
experimental default-on behavior is reviewed; no removal or default change is
authorized by this scorecard.

## Operational baseline — 2026-12-16

The complete 10-run samples, failures, revisions, and summary method are in
[operational-baseline.json](operational-baseline.json). `scripts/p0_aggregate.py`
regenerates the report from the raw local measurement files. All runs used
Python 3.13.7 on Linux WSL2, `GITSCRIBE_OFFLINE=1`, local embeddings disabled,
and separate process invocations. Index time is the indexing section within
the process; raw query and --help include CLI startup. The first invocation
was process cold; subsequent invocations had an uncontrolled OS cache. All
p95 values use linear interpolation over successful runs only. With n=10,
they are exploratory, not service objectives.

| Clean archived repository (revision prefix) | Files | Index p50 / p95 ms | DB median MB | Peak RSS median MB | Stored call target rate | Raw query p50 / p95 ms |
|---|---:|---:|---:|---:|---:|---:|
| homl (`723b3aa`) | 9 | 79.0 / 155.2 | 0.09 | 33.8 | 0.25 | 556.37 / 576.25 |
| lethe (`64659a3`) | 70 | 646.0 / 811.9 | 0.68 | 38.8 | 0.2434 | 555.34 / 585.97 |
| gitscribe (`c9e7be7`) | 154 | 766.5 / 840.1 | 1.40 | 45.3 | 0.3672 | 577.81 / 599.62 |

All 30 index and 30 raw-query runs completed. The rate is stored call edges
with resolved targets, not accuracy. These are relative small/medium/larger
local tiers; no genuinely large repository was measured. Provider token
cost, true OS-cold startup, and large-repository performance are not
measurable from this offline sample.

| Offline scanner, controlled fixture | Successes | p50 / p95 ms on successes | Failure |
|---|---:|---:|---|
| Ruff | 10/10 | 17.06 / 26.88 | None observed |
| Semgrep (local rules) | 7/10 | 2011.62 / 2586.26 | Three 15-second timeouts |
| Betterleaks | 10/10 | 420.19 / 449.70 | None observed |
| OSV scanner | Not run | Not measurable | Offline policy requires no vulnerability API calls |

Semgrep's successful-run p95 hides its 3/10 timeout rate and must never be
read as a reliability bound. A separate five-run `--legacy` diagnostic had
one timeout, so that flag has not been adopted as a fix.

Paired local `git commit --allow-empty` runs with the packaged commit-msg
hook had 10/10 successful pairs: no-hook p50/p95 5.78/11.27 ms,
hook 389.75/525.51 ms, and paired added time 385.79/518.40 ms. The
fixture's exit status does not establish hook correctness on varied messages.
Ten alternating --help process launches had Python direct p50/p95
405.18/447.69 ms and Go passthrough 423.62/452.28 ms. This measures
passthrough only, with no demonstrated startup benefit or reason to change
the installed default. Go daemon mode was not measured.

## Phase 2 feature decisions

The categories below apply the pre-measurement rule in [phase.md](../phase.md).
They are decisions about further investment, not validated user value.

| Feature | Current behavior and burden | Independent demand/quality | Decision and condition |
|---|---|---|---|
| Local review sandbox | Explicit `review --sandboxed` flag; local model setup, download/egress and timeout maintenance | None | Experimental; keep opt-in and cap work until accepted findings and model cost are measured |
| Merge preview | Explicit command and disposable worktree; model and Git conflict handling; standard init also adds an alias | None | Experimental; no default expansion or quality spend until independent conflict tasks are measured |
| PR memory | SQLite save on normal PR generation and read by merge preview; local storage and privacy lifecycle | None | Experimental; current automatic save conflicts with off-by-default rule; review a reversible opt-in migration before a behavior change |
| Commit-message hook | Standard init installs it and config enables it; 385.79 ms median paired overhead in fixture | None | Experimental; current default conflicts with off-by-default rule and the provisional ~200 ms hook budget; review a reversible opt-in migration before a behavior change |

No feature meets the evidence threshold for removal. Changing the existing
`standard` init profile or automatic PR-memory behavior would alter public
behavior and needs a separate compatibility decision. The immediate gate is
**REVISE**: resolve the default-on experimental features and scanner
reliability before treating P0/Phase 2 as complete or starting P3 evaluation.

## Provisional local sample (not a gate)

On 2026-12-15, `python scripts/quality_report.py --repo src --cache-state unknown --go-mode python` measured this dirty WSL checkout with embeddings disabled: 85 files, 745 symbols, 0.622 s index time, 0.902 MB index, and 41.2 MB process peak RSS. This is one run with unknown cache state. It is neither a pinned-repository baseline nor evidence of user adoption. Hook overhead and command latency distributions were unmeasured in this earlier sample; non-author usage remains unmeasured.

The same checkout's `python scripts/p0_profile.py --runs 3 --out /tmp/gitscribe-p0-stage12.json` reported a 1007.2 ms median `--help` process time, 853.9 ms median CLI import time, and 44,564 KB peak import RSS on this WSL host. Three runs are too few for a stable latency percentile or a Go cutover decision.
