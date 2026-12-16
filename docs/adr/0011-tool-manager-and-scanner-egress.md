# 0011 — Tool manager, SHA-256-pinned scanners, and scanner egress enforcement

Status: proposed · Phase: P3 · Touches: `core/tools.py` (new), the four scanner adapters, `validation/analysis/runner.py`,
`config_schema.py` (`tools.mode`), `config_trust.py` (`tools` is user-only), `gitscribe tools`, `doctor`

## Context
Scanners were resolved with `shutil.which` at call time: no version pin, no integrity check, and nothing to say which
binary ran. `ScannerCommand.network_required` was set by semgrep/osv-scanner/betterleaks but never enforced, so
with egress off a scanner could still call its vulnerability or rule API (security.md 3.9 and 7).

## Decision
- `core/tools.py` resolves each scanner by policy (`tools.mode`, user-level or `GITSCRIBE_TOOLS_MODE`, never repo config):
  `auto` (verified managed copy if installed, else PATH: today's behaviour), `managed` (managed only; missing = did-not-run),
  `system` (PATH only; version-checked and reported, `use_system`).
- A managed binary runs only if its SHA-256 matches the pin. A failed verification is never executed and never silently
  replaced by a PATH binary. The execution path trusts an unchanged (size, mtime) for speed; `gitscribe tools verify`
  always re-hashes.
- Pins live in a USER-level lock file. **No URLs or checksums are shipped**: they must come from the publisher's release
  page via `gitscribe tools pin`. Install refuses without a valid pinned SHA-256. Downloads use
  `egress_gateway.fetch_to_file` (https, consent, offline, size cap, ledger). Offline: `tools install --from-file`.
- Extraction writes exactly one named regular file (no `extractall`, no traversal, size cap), staged then renamed into an
  owner-only directory. ruff and semgrep are Python packages: they are resolved and version-checked, never installed by
  GitScribe (the command is printed).
- `run_scanner_command` now refuses a `network_required` command when egress is offline (a failed job, never a clean
  pass) and records permitted ones in the egress ledger. With the default `semgrep_config: p/default` (registry) semgrep
  therefore does not run offline; a local rules path still does.
- Default behaviour is unchanged for users who do nothing (`auto`, nothing pinned, PATH binary, bare argv[0]).

## Consequences
Offline users must point semgrep at a local ruleset or accept did-not-run. `min_version` (optional, per pin) turns an
old PATH binary into did-not-run. A Windows semgrep install remains unsupported upstream.

## Reversal condition
If `auto` mode adds measurable latency to `verify` (resolution is two `stat`s plus a PATH lookup) or the stat fast path
ever accepts a modified binary in the harness, tighten verification before shipping.
