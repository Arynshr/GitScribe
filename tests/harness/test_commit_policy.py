"""Batch C: configurable commit-message policy (`commit_message:`)."""

from __future__ import annotations

import pytest

from gitscribe.core import commit_message as cm, hooks

STRICT = {"types": ["feat", "fix", "deploy"], "scopes": ["api", "ui"], "require_scope": True, "max_subject_length": 30}


def test_defaults_accept_and_reject_like_before():
    for ok in ("feat: add x", "fix(api)!: handle y", "chore: bump"):
        assert hooks.validate_subject(ok) is None
    for bad in ("wip: x", "feat:missing space", "Feat: upper", ""):
        assert hooks.validate_subject(bad)
    assert hooks.COMMIT_RE.match("feat(ui): x")


def test_default_prompt_is_unchanged():
    assert cm.build_system(None) == cm.build_system({}) == cm.SYSTEM
    assert "feat fix build chore ci docs style refactor perf test" in cm.SYSTEM
    assert "imperative mood, at most 72 characters" in cm.SYSTEM


def test_custom_types_scopes_and_length():
    assert hooks.validate_subject("deploy(api): ship it", STRICT) is None
    assert "required" in hooks.validate_subject("feat: add x", STRICT)
    assert "not allowed" in hooks.validate_subject("feat(db): add x", STRICT)
    assert "limit is 30" in hooks.validate_subject("feat(api): " + "a" * 40, STRICT)
    assert hooks.validate_subject("docs(api): x", STRICT)  # docs is not an allowed type here


def test_custom_type_drives_the_version_bump():
    assert hooks.bump_for_commit("deploy(api)!: x", "", {"types": ["deploy"]}) == "major"
    assert hooks.bump_for_commit("feat(api): x", "", STRICT) == "minor"
    assert hooks.bump_for_commit("zzz: x", "") == "patch"


def test_prompt_reflects_the_policy():
    prompt = cm.build_system(STRICT)
    assert "feat fix deploy" in prompt and "must be one of: api ui" in prompt and "30 characters" in prompt


def test_validate_message_uses_settings():
    assert cm.validate_message("feat(api): ok\n\nbody", STRICT) is None
    assert cm.validate_message("feat: ok", STRICT)


def test_schema_rejects_bad_values():
    from pydantic import ValidationError

    from gitscribe.core.config_schema import CommitMessageConfig

    assert CommitMessageConfig().types[0] == "feat" and CommitMessageConfig().max_subject_length is None
    for bad in ({"types": []}, {"types": ["Feat"]}, {"scopes": ["a b"]}, {"max_subject_length": 0}, {"max_subject_length": 500}):
        with pytest.raises(ValidationError):
            CommitMessageConfig(**bad)
