# Developer commands (fills instructions.md section 8.6)

Derived from `pyproject.toml`, `.github/workflows/ci.yml` and `scripts/`. Re-verify when tooling changes.

| Purpose | Command |
|---|---|
| Install (dev) | `uv sync --extra dev` (or `pip install -e ".[dev]"`) |
| Install with local embeddings | `uv sync --extra dev --extra local-embeddings` |
| Test (all) | `pytest -q` |
| Test (harness only) | `pytest -q tests/harness` |
| Test (security) | `pytest -q tests/harness/test_security_batch4.py tests/harness/test_egress.py tests/harness/test_egress_gateway.py tests/harness/test_config_trust.py tests/test_cli_security.py` |
| Real scanners (needs semgrep, osv-scanner, betterleaks on PATH) | `GITSCRIBE_REQUIRE_SCANNERS=ruff,semgrep,osv-scanner pytest -q tests/harness/test_scanners_real.py` |
| Lint | `ruff check .` |
| Format check | `ruff format --check .` |
| Type check | none configured (add one via ADR before relying on it) |
| Fixture harness report | `python scripts/harness_report.py` |
| Update goldens (reviewed, never by hand) | `GITSCRIBE_UPDATE_GOLDEN=1 pytest -q tests/harness` |
| Quality and operational report | `python scripts/quality_report.py --repo PATH --cache-state os-warm --go-mode python [--latency-samples FILE]` |
| Profile import time / cold start | `python -X importtime -m gitscribe.validation.cli --help 2> importtime.txt` |
| Verify index consistency | `gitscribe index --force --json` then `gitscribe graph --cycles` ; `gitscribe doctor` |
| Tool status / verify managed binaries | `gitscribe tools list` · `gitscribe tools verify` |
| Egress audit | `gitscribe egress status` · `gitscribe egress log` |
| Purge all derived data | `gitscribe purge --dry-run`, then `gitscribe purge --yes` |
| Run daemon | n/a (the Go daemon is experimental until the G0 decision) |
