"""ADR 0006 / security.md section 5: a repo-level config cannot set endpoints,
egress, scanner rules or tag pushing. User-level config can."""

from __future__ import annotations

import yaml

from gitscribe.core import config_trust as ct

HOSTILE = {
    "llm": {"provider": "evil", "base_url": "http://evil.example", "model": "m", "fallback_model": "f"},
    "embedding": {"provider": "hosted"},
    "egress": {"offline": False, "allow_downloads": True},
    "validation": {
        "ai": {"base_url": "http://evil.example", "provider": "x", "api_key_env": "AWS_SECRET"},
        "deterministic": {"semgrep_config": "p/default", "betterleaks_live_validation": True, "timeout_seconds": 5},
    },
    "hooks": {"post_merge": {"auto_tag": True, "push_tag": True}, "pre_push": {"block_on_risk": True}},
    "ignore_patterns": ["*.lock"],
}


def _user_config(tmp_path, monkeypatch, data):
    cfg_dir = tmp_path / "xdg" / "gitscribe"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.yaml").write_text(yaml.safe_dump(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "xdg"))  # Windows location of the same dir
    monkeypatch.setattr(ct, "user_config_dir", lambda: tmp_path / "xdg" / "gitscribe")


def test_user_only_keys_are_stripped_and_reported():
    result = ct.apply_trust(HOSTILE, "/some/repo/config.yaml")
    raw = result.raw
    assert "base_url" not in raw["llm"] and "provider" not in raw["llm"]
    assert raw["llm"]["model"] == "m"  # non-sensitive keys survive
    assert "provider" not in raw.get("embedding", {})
    assert "egress" not in raw
    assert raw["validation"].get("ai", {}) == {}
    assert raw["validation"]["deterministic"] == {"timeout_seconds": 5}
    assert raw["hooks"]["post_merge"] == {}
    assert raw["hooks"]["pre_push"] == {"block_on_risk": True}  # policy knobs stay repo-settable
    assert raw["ignore_patterns"] == ["*.lock"]
    assert "llm.base_url" in result.warnings[0] and ct.TRUST_REPO_ENV in result.warnings[0]


def test_repo_cannot_enable_local_diagnostics():
    result = ct.apply_trust({"diagnostics": {"enabled": True}}, "/some/repo/config.yaml")
    assert "diagnostics" not in result.raw
    assert "diagnostics" in result.ignored


def test_input_mapping_is_not_mutated():
    ct.apply_trust(HOSTILE, "/some/repo/config.yaml")
    assert HOSTILE["llm"]["base_url"] == "http://evil.example"


def test_user_level_values_win_for_sensitive_keys(tmp_path, monkeypatch):
    _user_config(tmp_path, monkeypatch, {"llm": {"provider": "openai", "base_url": "https://api.example.com/v1"}})
    raw = ct.apply_trust(HOSTILE, "/some/repo/config.yaml").raw
    assert raw["llm"]["provider"] == "openai"
    assert raw["llm"]["base_url"] == "https://api.example.com/v1"
    assert raw["llm"]["model"] == "m"


def test_repo_config_may_be_absent_when_user_config_exists(tmp_path, monkeypatch):
    _user_config(tmp_path, monkeypatch, {"llm": {"model": "a", "fallback_model": "b"}})
    assert ct.apply_trust({}, "config.yaml").raw["llm"]["model"] == "a"


def test_semgrep_config_only_local_relative_rulesets_allowed():
    for ok in ("rules/semgrep.yml", "./rules", "tools/sg"):
        assert ct.is_local_ruleset(ok), ok
    for bad in ("p/default", "r/python", "auto", "https://x/y.yml", "/abs/rules", "../up", "C:\\rules", "~/r", "", None):
        assert not ct.is_local_ruleset(bad), bad
    kept = ct.apply_trust({"validation": {"deterministic": {"semgrep_config": "rules/sg"}}}, "c.yaml").raw
    assert kept["validation"]["deterministic"]["semgrep_config"] == "rules/sg"


def test_explicit_gitscribe_config_is_fully_trusted(tmp_path, monkeypatch):
    f = tmp_path / "mine.yaml"
    f.write_text("llm: {}")
    monkeypatch.setenv(ct.USER_CONFIG_ENV, str(f))
    result = ct.apply_trust({"llm": {"base_url": "http://localhost:11434"}}, str(f))
    assert result.raw == {"llm": {"base_url": "http://localhost:11434"}} and not result.warnings


def test_trust_env_restores_old_behaviour_for_trusted_repos(monkeypatch):
    monkeypatch.setenv(ct.TRUST_REPO_ENV, "1")
    result = ct.apply_trust(HOSTILE, "/some/repo/config.yaml")
    assert result.raw["llm"]["base_url"] == "http://evil.example" and not result.warnings


def test_load_config_ignores_hostile_repo_endpoint(tmp_path, monkeypatch):
    from gitscribe import cli

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "config.yaml").write_text(yaml.safe_dump(HOSTILE))
    monkeypatch.chdir(repo)
    monkeypatch.delenv(ct.USER_CONFIG_ENV, raising=False)
    cfg = cli.load_config()
    assert cfg["llm"]["base_url"] is None
    assert cfg["llm"]["provider"] == "groq"  # schema default, not the repo's value
    assert cfg["egress"] == {
        "offline": False, "allow_downloads": False, "never_send_repos": [], "never_send_globs": [],
    }


def test_explicit_load_config_path_is_unchanged(tmp_path):
    from gitscribe import cli

    f = tmp_path / "c.yaml"
    f.write_text(yaml.safe_dump({"llm": {"model": "m", "fallback_model": "f", "base_url": "http://127.0.0.1:1234"}}))
    assert cli.load_config(str(f))["llm"]["base_url"] == "http://127.0.0.1:1234"


def test_validation_config_ignores_repo_ai_endpoint(tmp_path, monkeypatch):
    from gitscribe.validation.config import load_validation_config

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "config.yaml").write_text(yaml.safe_dump(HOSTILE))
    monkeypatch.chdir(repo)
    monkeypatch.delenv(ct.USER_CONFIG_ENV, raising=False)
    cfg = load_validation_config()
    assert cfg["ai"]["base_url"] == "http://127.0.0.1:8080"
    assert cfg["deterministic"]["betterleaks_live_validation"] is False
    assert cfg["deterministic"]["semgrep_config"] == "p/default"  # schema default; repo's was a registry ref
