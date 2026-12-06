# ADR 0005 — Go front door and worker protocol (experimental, dormant)
Status: implemented as an optional binary. Default cutover awaits measured evidence (`docs/p3/g0-decision.md`).
**Context.** phase.md P4: Go binary as entry point, Python unchanged behind it.
**Choices.**
- Front door `go/cmd/gitscribe`: Go-native commands (`version`, `doctor`, `daemon …`) never spawn Python. Every other command is a direct passthrough exec of the Python CLI with inherited stdio and propagated exit code (zero behaviour change, trivially reversible).
- Optional daemon (`--via-daemon`): unix socket in a per-user 0700 runtime dir, lockfile, stale cleanup, graceful shutdown. Windows: unsupported in P4 (passthrough only); named pipes need a non-stdlib dependency, deferred.
- Worker protocol: newline-delimited JSON-RPC 2.0 over the worker's stdio; methods `handshake`, `ping`, `run`, `shutdown`; `protocol` version mismatch fails closed.
- **One worker per repo root**, started with that cwd: the Python package fixes state paths at import time from the cwd (`INDEX_DB_PATH = Path.cwd()/"Storage"/…`, finding D6), so a shared worker would mix repos' indexes.
- Credentials travel in the `run` request's `env` (in memory, per job), never argv or disk.
**Stop-loss (phase.md P4).** No measurable latency/UX benefit, or provisioning worsens first run → delete `go/`; Python package is unaffected.
**Reversal.** `rm -r go/ src/gitscribe/worker.py`.
