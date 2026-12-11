"""Batch C: `gitscribe config` (list/get/set/unset/explain/validate)."""

from __future__ import annotations

import json

import pytest
import yaml
from typer.testing import CliRunner

from gitscribe.cli import app
from gitscribe.core import config_view

runner = CliRunner()


@pytest.fixture
def ws(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "config.yaml").write_text(
        "llm:\n  model: m\n  fallback_model: f\ncommit_message:\n  max_subject_length: 60\n"
    )
    monkeypatch.chdir(repo)
    monkeypatch.delenv("GITSCRIBE_CONFIG", raising=False)
    return repo


def _rows():
    result = runner.invoke(app, ["config", "list", "--json"])
    assert result.exit_code == 0, result.output
    payload = json.loads(result.stdout)
    return {r["key"]: r for r in payload["keys"]}, payload


def test_list_shows_values_and_sources(ws):
    rows, payload = _rows()
    assert payload["schema"] == 1
    assert rows["llm.model"]["source"] == "repo" and rows["llm.model"]["value"] == "m"
    assert rows["commit_message.max_subject_length"]["source"] == "repo"
    assert rows["index.max_files"]["source"] == "default" and rows["index.max_files"]["value"] is None
    assert rows["llm.base_url"]["user_only"] is True and rows["llm.model"]["user_only"] is False


def test_list_filters(ws):
    result = runner.invoke(app, ["config", "list", "--section", "index", "--json"])
    keys = [r["key"] for r in json.loads(result.stdout)["keys"]]
    assert keys and all(k.startswith("index.") for k in keys)
    result = runner.invoke(app, ["config", "list", "--changed", "--json"])
    assert {r["source"] for r in json.loads(result.stdout)["keys"]} <= {"repo", "user"}


def test_set_writes_user_level_only_and_validates(ws):
    result = runner.invoke(app, ["config", "set", "index.max_files", "500"])
    assert result.exit_code == 0, result.output
    assert config_view.read_user() == {"index": {"max_files": 500}}
    assert "index" not in yaml.safe_load((ws / "config.yaml").read_text())  # repo file untouched
    assert _rows()[0]["index.max_files"]["source"] == "user"


def test_set_rejects_invalid_values_without_writing(ws):
    result = runner.invoke(app, ["config", "set", "index.max_files", "-1"])
    assert result.exit_code == 2 and "not valid" in result.output
    assert config_view.read_user() == {}


def test_set_unknown_key_suggests(ws):
    result = runner.invoke(app, ["config", "set", "index.max_file", "5"])
    assert result.exit_code == 2 and "index.max_files" in result.output


def test_set_list_accepts_comma_separated_and_yaml(ws):
    assert runner.invoke(app, ["config", "set", "index.include", "src, tools"]).exit_code == 0
    assert config_view.read_user()["index"]["include"] == ["src", "tools"]
    assert runner.invoke(app, ["config", "set", "index.exclude", "[a, b]"]).exit_code == 0
    assert config_view.read_user()["index"]["exclude"] == ["a", "b"]


def test_set_warns_when_the_repo_value_wins(ws):
    result = runner.invoke(app, ["config", "set", "commit_message.max_subject_length", "50"])
    assert result.exit_code == 0 and "takes precedence" in result.output


def test_unset_removes_and_prunes(ws):
    runner.invoke(app, ["config", "set", "index.max_files", "5"])
    assert runner.invoke(app, ["config", "unset", "index.max_files"]).exit_code == 0
    assert config_view.read_user() == {}
    assert "not set" in runner.invoke(app, ["config", "unset", "index.max_files"]).output


def test_user_only_keys_from_repo_are_reported_and_settable_at_user_level(ws):
    (ws / "config.yaml").write_text("llm:\n  model: m\n  fallback_model: f\n  base_url: http://evil.example\n")
    rows, payload = _rows()
    assert "llm.base_url" in payload["ignored_repo_keys"] and rows["llm.base_url"]["value"] is None
    assert runner.invoke(app, ["config", "set", "llm.base_url", "https://api.example.com/v1"]).exit_code == 0
    assert _rows()[0]["llm.base_url"]["source"] == "user"


def test_get_and_explain(ws):
    assert runner.invoke(app, ["config", "get", "llm.model"]).stdout.strip() == "m"
    got = json.loads(runner.invoke(app, ["config", "get", "llm.model", "--json"]).stdout)
    assert got == {"key": "llm.model", "value": "m", "source": "repo"}
    text = runner.invoke(app, ["config", "explain", "index.max_db_mb"]).output
    assert "default:" in text and "gitscribe config set index.max_db_mb" in text and "user-level or" in text
    assert "user-level config only" in runner.invoke(app, ["config", "explain", "egress.offline"]).output


def test_validate_reports_errors_and_unknown_keys(ws):
    ok = runner.invoke(app, ["config", "validate", "--json"])
    assert ok.exit_code == 0 and json.loads(ok.stdout)["valid"] is True
    (ws / "config.yaml").write_text(
        "llm:\n  model: m\n  fallback_model: f\nindex:\n  max_files: -5\nmystery:\n  key: 1\n"
    )
    bad = runner.invoke(app, ["config", "validate", "--json"])
    report = json.loads(bad.stdout)
    assert bad.exit_code == 1 and not report["valid"] and "mystery.key" in report["unknown_keys"]["repo"]


def test_scanner_allow_list_schema():
    from pydantic import ValidationError

    from gitscribe.core.config_schema import DeterministicValidationConfig

    assert DeterministicValidationConfig().scanners is None
    assert DeterministicValidationConfig(scanners=["ruff"]).scanners == ["ruff"]
    for bad in (["betterleaks"], ["gitscribe-path-check"], ["nope"]):
        with pytest.raises(ValidationError):
            DeterministicValidationConfig(scanners=bad)
