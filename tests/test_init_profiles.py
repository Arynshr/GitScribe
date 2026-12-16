import pytest
from typer.testing import CliRunner

from gitscribe import init_profiles
from gitscribe.cli import app

runner = CliRunner()


def test_profiles_resolve_in_stable_order():
    assert init_profiles.resolve_features("minimal", None) == ["index"]
    assert init_profiles.resolve_features(None, None) == ["hooks", "alias", "llm"]
    assert init_profiles.resolve_features("full", None)[-2:] == ["index", "embeddings"]


def test_features_override_profile_and_reject_unknown():
    assert init_profiles.resolve_features("full", "index,hooks") == ["hooks", "index"]
    with pytest.raises(init_profiles.InitSelectionError):
        init_profiles.resolve_features(None, "hooks,bogus")
    with pytest.raises(init_profiles.InitSelectionError):
        init_profiles.resolve_features("huge", None)


def test_dry_run_changes_nothing(tmp_path, monkeypatch):
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--dry-run"])
    assert result.exit_code == 0
    assert list((tmp_path / ".git" / "hooks").iterdir()) == []
    assert "hooks" in result.output


def test_minimal_profile_needs_no_git_repo_and_installs_no_hooks(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["init", "--features", "embeddings", "--yes"])
    assert result.exit_code == 0
    assert not (tmp_path / ".git").exists()


def test_bad_profile_exits_2(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert runner.invoke(app, ["init", "--profile", "nope"]).exit_code == 2


def test_doctor_json(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = runner.invoke(app, ["doctor", "--json"])
    assert result.exit_code == 0
    assert '"name": "git repo"' in result.output
