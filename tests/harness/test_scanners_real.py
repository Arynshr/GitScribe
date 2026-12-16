"""Batch 3: the real semgrep, osv-scanner and betterleaks binaries behind the scanner adapters.

Every test is skipped when its binary is absent, EXCEPT for scanners named in
GITSCRIBE_REQUIRE_SCANNERS (comma separated, set by the CI `scanners` job): there a missing binary is a
failure, so a broken install can never turn the job into a silent all-skipped green.

Invariants asserted (hardline 5): a scanner that failed, hung, was missing or was refused is never a
clean pass. Nothing here needs network access: semgrep runs a local rule file, osv-scanner and
betterleaks are only exercised on paths that do not query an API.
"""

from __future__ import annotations

import os
import shutil
import sys

import pytest

from gitscribe.core import egress_gateway, tools
from gitscribe.validation.analysis.models import AnalysisScope
from gitscribe.validation.analysis.runner import ScannerExecutionError, run_scanner_command
from gitscribe.validation.analysis.scanners.betterleaks_scanner import BetterleaksScanner
from gitscribe.validation.analysis.scanners.osv_scanner import OSVScanner
from gitscribe.validation.analysis.scanners.semgrep_scanner import SemgrepScanner

pytestmark = [pytest.mark.real_scanner]
win_runner = pytest.mark.xfail(
    sys.platform == "win32", strict=False, reason="H9/H10: Windows runner fix awaits a Windows CI run"
)

REQUIRED = {t.strip() for t in os.environ.get("GITSCRIBE_REQUIRE_SCANNERS", "").split(",") if t.strip()}


def require(tool: str) -> None:
    if shutil.which(tool):
        return
    if tool in REQUIRED:
        pytest.fail(f"{tool} is required by GITSCRIBE_REQUIRE_SCANNERS but is not on PATH")
    pytest.skip(f"{tool} not installed")


def run(scanner, scope, config=None):
    cmd = scanner.build_command(scope, config or {})
    assert cmd is not None, "adapter declined to build a command for an in-scope file"
    if scanner.name == "semgrep":
        # The subprocess environment is intentionally scrubbed; keep Semgrep's
        # writable settings and logs inside this test's temporary working directory.
        cmd.env["SEMGREP_SETTINGS_FILE"] = os.path.join(os.getcwd(), ".semgrep-settings.yaml")
        cmd.env["SEMGREP_LOG_FILE"] = os.path.join(os.getcwd(), ".semgrep.log")
    return cmd, scanner.parse(run_scanner_command(cmd), scope)


# --- semgrep -------------------------------------------------------------------------------

RULE = """rules:
  - id: gitscribe-harness-eval
    languages: [python]
    message: eval() of dynamic input
    severity: ERROR
    pattern: eval(...)
"""


@pytest.fixture
def semgrep_tree(tmp_path, monkeypatch):
    (tmp_path / "rules.yaml").write_text(RULE)
    (tmp_path / "bad.py").write_text("x = eval(input())\n")
    (tmp_path / "ok.py").write_text("x = 1\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path


@win_runner
def test_semgrep_finds_a_seeded_issue_with_a_local_rule(semgrep_tree):
    require("semgrep")
    cmd, findings = run(
        SemgrepScanner(), AnalysisScope(files=["bad.py"]), {"semgrep_config": "rules.yaml", "timeout_seconds": 120}
    )
    assert cmd.network_required is False  # a local ruleset must not need the registry
    assert "--metrics=off" in cmd.args
    assert any(f.rule_id.endswith("gitscribe-harness-eval") and f.file == "bad.py" for f in findings)


@win_runner
def test_semgrep_clean_file_is_clean(semgrep_tree):
    require("semgrep")
    _, findings = run(
        SemgrepScanner(), AnalysisScope(files=["ok.py"]), {"semgrep_config": "rules.yaml", "timeout_seconds": 120}
    )
    assert findings == []


@win_runner
def test_semgrep_bad_config_is_a_failure_not_a_clean_pass(semgrep_tree):
    require("semgrep")
    (semgrep_tree / "broken.yaml").write_text("rules: [this is: not valid\n")
    scanner, scope = SemgrepScanner(), AnalysisScope(files=["bad.py"])
    cmd = scanner.build_command(scope, {"semgrep_config": "broken.yaml", "timeout_seconds": 120})
    with pytest.raises(ScannerExecutionError):
        scanner.parse(run_scanner_command(cmd), scope)


@win_runner
def test_semgrep_hitting_its_timeout_is_raised(semgrep_tree):
    require("semgrep")
    cmd = SemgrepScanner().build_command(
        AnalysisScope(files=["bad.py"]), {"semgrep_config": "rules.yaml", "timeout_seconds": 0.05}
    )
    with pytest.raises(ScannerExecutionError, match="did not finish"):
        run_scanner_command(cmd)


def test_semgrep_with_a_registry_ruleset_is_refused_offline(semgrep_tree, monkeypatch):
    # needs no binary: the runner refuses before spawning anything
    monkeypatch.setenv(egress_gateway.OFFLINE_ENV, "1")
    cmd = SemgrepScanner().build_command(AnalysisScope(files=["bad.py"]), {"semgrep_config": "p/default"})
    assert cmd.network_required is True
    with pytest.raises(ScannerExecutionError, match="offline"):
        run_scanner_command(cmd)


# --- betterleaks ---------------------------------------------------------------------------


@win_runner
def test_betterleaks_finds_a_seeded_secret(tmp_path, monkeypatch):
    require("betterleaks")
    monkeypatch.chdir(tmp_path)
    # synthetic, not a real credential; deliberately NOT AWS's documented example key, which
    # secret scanners allowlist
    (tmp_path / "config.py").write_text('GITHUB_TOKEN = "ghp_' + "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9vW1xY3zA5" + '"\n')
    cmd, findings = run(BetterleaksScanner(), AnalysisScope(files=["config.py"]), {"timeout_seconds": 120})
    assert cmd.network_required is False  # live validation is off by default
    assert findings, "seeded secret was not detected (verify the adapter's CLI flags against this betterleaks version)"


@win_runner
def test_betterleaks_clean_tree_is_clean(tmp_path, monkeypatch):
    require("betterleaks")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ok.py").write_text("x = 1\n")
    _, findings = run(BetterleaksScanner(), AnalysisScope(files=["ok.py"]), {"timeout_seconds": 120})
    assert findings == []


# --- osv-scanner ---------------------------------------------------------------------------


def test_osv_is_refused_offline_before_it_runs(tmp_path, monkeypatch):
    # needs no binary: the dependency scanner queries a vulnerability API, so egress-off means it
    # does not run (reported as a failed job, never as "no vulnerabilities")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("requests==2.0.0\n")
    monkeypatch.setenv(egress_gateway.OFFLINE_ENV, "1")
    cmd = OSVScanner().build_command(AnalysisScope(files=["requirements.txt"]), {})
    assert cmd.network_required is True
    with pytest.raises(ScannerExecutionError, match="offline"):
        run_scanner_command(cmd)


@win_runner
def test_osv_hitting_its_timeout_is_raised(tmp_path, monkeypatch):
    require("osv-scanner")
    monkeypatch.chdir(tmp_path)
    (tmp_path / "requirements.txt").write_text("requests==2.0.0\n")
    cmd = OSVScanner().build_command(AnalysisScope(files=["requirements.txt"]), {"timeout_seconds": 0.05})
    with pytest.raises(ScannerExecutionError):
        run_scanner_command(cmd)


# --- tool manager against the real binaries ------------------------------------------------


@pytest.mark.parametrize("tool", sorted(tools.KNOWN_TOOLS))
def test_installed_scanners_resolve_and_report_a_version(tool, tmp_path, monkeypatch):
    require(tool)
    if tool == "semgrep":
        monkeypatch.setenv("SEMGREP_SETTINGS_FILE", str(tmp_path / "semgrep-settings.yaml"))
        monkeypatch.setenv("SEMGREP_LOG_FILE", str(tmp_path / "semgrep.log"))
    r = tools.resolve(tool, check_version=True)
    assert r.usable and r.source in ("system", "managed")
    assert r.version is not None, f"could not parse `{tool} --version`; update tools.parse_version"


@pytest.mark.parametrize("tool", sorted(tools.KNOWN_TOOLS))
def test_missing_scanner_is_reported_as_did_not_run(tool, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert tools.preflight_reason(tool) == f"{tool} not found on PATH"
