"""`gitscribe purge` and `gitscribe egress`: the user-facing side of security.md sections 3 and 10."""

from __future__ import annotations

import json

import pytest
from typer.testing import CliRunner

from gitscribe.cli import app
from gitscribe.core import egress_gateway as gw
from gitscribe.core import paths

runner = CliRunner()


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("GITSCRIBE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "data")
    (tmp_path / "state").mkdir()
    (tmp_path / "state" / "gitscribe_index.db").write_text("x" * 2048)
    monkeypatch.chdir(tmp_path)
    return tmp_path / "state"


def test_purge_dry_run_lists_and_removes_nothing(state):
    result = runner.invoke(app, ["purge", "--dry-run"])
    assert result.exit_code == 0 and "gitscribe_index.db" in result.output
    assert (state / "gitscribe_index.db").exists()


def test_purge_refuses_without_yes_when_not_interactive(state):
    result = runner.invoke(app, ["purge"])
    assert result.exit_code == 2 and (state / "gitscribe_index.db").exists()


def test_purge_yes_removes_everything_gitscribe_wrote(state):
    gw.record("llm", "api.example.com", 5)
    result = runner.invoke(app, ["purge", "--yes"])
    assert result.exit_code == 0
    assert not (state / "gitscribe_index.db").exists() and not (state / gw.LEDGER_NAME).exists()
    assert runner.invoke(app, ["purge", "--yes"]).output.strip().startswith("nothing to purge")


def test_egress_log_empty_then_shows_entries_without_payloads(state):
    assert "no outbound calls" in runner.invoke(app, ["egress", "log"]).output
    gw.record("llm", "api.example.com", 321, detail="model-x")
    gw.record("download", "huggingface.co", 99, status="denied")
    out = runner.invoke(app, ["egress", "log"]).output
    assert "api.example.com" in out and "321 B" in out and "[denied]" in out
    data = json.loads(runner.invoke(app, ["egress", "log", "--json", "--kind", "llm"]).output)
    assert [r["destination"] for r in data["entries"]] == ["api.example.com"]
    assert data["bytes_by_destination"] == {"api.example.com": 321}


def test_egress_status_reports_policy(state, monkeypatch):
    monkeypatch.setenv(gw.OFFLINE_ENV, "1")
    info = json.loads(runner.invoke(app, ["egress", "status", "--json"]).output)
    assert info["offline"] is True and info["this_repo_never_send"] is None
    assert info["never_send_globs"] == [] and info["ledger_entries"] == 0
