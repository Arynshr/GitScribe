"""Fault injection on the scanner runner/adapters and the real ruff scanner.
Invariant (hardline 5): a scanner that failed or did not run is never a clean pass."""

from __future__ import annotations

import shutil
import sys

import pytest

from gitscribe.validation.analysis.models import AnalysisScope, ProcessResult, ScannerCommand
from gitscribe.validation.analysis.runner import ScannerExecutionError, run_scanner_command
from gitscribe.validation.analysis.scanners.ruff_scanner import RuffScanner
from gitscribe.validation.analysis.scanners.semgrep_scanner import SemgrepScanner

pytestmark = pytest.mark.fault_injection
win_runner = pytest.mark.xfail(
    sys.platform == "win32", strict=False,
    reason="H9/H10: Windows runner fix awaits a Windows CI run",
)


def _py(code, **kw):
    return ScannerCommand(args=[sys.executable, "-c", code], **kw)


def _result(**kw):
    base = {"args": ["ruff"], "returncode": 0, "stdout": "", "stderr": ""}
    return ProcessResult(**{**base, **kw})


SCOPE = AnalysisScope(files=["x.py"])


def test_local_semgrep_command_disables_network_version_check(tmp_path):
    target = tmp_path / "x.py"
    target.write_text("x = 1\n")
    rules = tmp_path / "rules.yaml"
    rules.write_text("rules: []\n")
    command = SemgrepScanner().build_command(
        AnalysisScope(files=[str(target)]), {"semgrep_config": str(rules)}
    )
    assert command is not None
    assert not command.network_required
    assert "--disable-version-check" in command.args
    assert command.env["SEMGREP_ENABLE_VERSION_CHECK"] == "0"


@win_runner
def test_crash_is_reported_not_clean():
    res = run_scanner_command(_py("import sys; sys.exit(3)"))
    assert res.returncode == 3
    with pytest.raises(ScannerExecutionError):
        RuffScanner().parse(res, SCOPE)


@win_runner
def test_hang_is_killed_and_raised():
    with pytest.raises(ScannerExecutionError):
        run_scanner_command(_py("import time; time.sleep(60)", timeout_seconds=1))


def test_missing_binary_raises():
    with pytest.raises(ScannerExecutionError):
        run_scanner_command(ScannerCommand(args=["gitscribe-no-such-scanner-binary"]))


@win_runner
def test_oversized_output_is_capped():
    res = run_scanner_command(_py("print('x' * 2000000)", max_output_bytes=1000))
    assert res.truncated and len(res.stdout) <= 1000


@win_runner
def test_environment_is_scrubbed(monkeypatch):
    monkeypatch.setenv("GITSCRIBE_SEEDED_SECRET", "sk-seeded-fake-key")
    res = run_scanner_command(_py("import os; print(sorted(os.environ))"))
    assert "GITSCRIBE_SEEDED_SECRET" not in res.stdout and "sk-seeded" not in res.stderr


@pytest.mark.parametrize("stdout", ["{not json", '[{"code": "F401"', "<html>429</html>"])
def test_malformed_or_truncated_output_never_parses_clean(stdout):
    with pytest.raises(ScannerExecutionError):
        RuffScanner().parse(_result(returncode=1, stdout=stdout, truncated=True), SCOPE)


@pytest.mark.parametrize("rc", [2, 101, -9, None])
def test_unexpected_exit_codes_raise(rc):
    with pytest.raises(ScannerExecutionError):
        RuffScanner().parse(_result(returncode=rc, stderr="boom"), SCOPE)


# ---- real ruff ----

needs_ruff = pytest.mark.skipif(not shutil.which("ruff"), reason="ruff not on PATH")


def _run_ruff(path):
    scope = AnalysisScope(files=[str(path)])
    scanner = RuffScanner()
    cmd = scanner.build_command(scope, {})
    assert cmd is not None
    return scanner.parse(run_scanner_command(cmd), scope)


@pytest.mark.real_scanner
@needs_ruff
@win_runner
def test_real_ruff_finds_unused_import(tmp_path):
    f = tmp_path / "bad.py"
    f.write_text("import os\n")
    assert any(x.rule_id == "F401" for x in _run_ruff(f))


@pytest.mark.real_scanner
@needs_ruff
@win_runner
def test_real_ruff_clean_file_has_no_findings(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text("x = 1\n")
    assert _run_ruff(f) == []


@pytest.mark.real_scanner
@needs_ruff
@win_runner
def test_real_ruff_syntax_error_is_a_finding(tmp_path):
    f = tmp_path / "syntax.py"
    f.write_text("def (:\n")
    assert len(_run_ruff(f)) >= 1
