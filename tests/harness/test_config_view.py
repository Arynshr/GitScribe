"""Pure helpers behind `gitscribe config`."""

from __future__ import annotations

import stat

from gitscribe.core import config_trust as ct, config_view as cv

DATA = {"llm": {"model": "m"}, "index": {"include": ["src"]}}
LIST_LEAF = cv.Leaf("index.include", "list[str]", [], "", True)
STR_LEAF = cv.Leaf("llm.model", "str", "", "")


def test_flatten_get_set_unset():
    assert cv.flatten(DATA) == {"llm.model": "m", "index.include": ["src"]}
    assert cv.get_path(DATA, "llm.model") == "m" and cv.get_path(DATA, "x.y", 7) == 7
    added = cv.set_path(DATA, "egress.offline", True)
    assert added["egress"] == {"offline": True} and "egress" not in DATA
    removed, ok = cv.unset_path(added, "egress.offline")
    assert ok and "egress" not in removed  # empty section pruned
    assert cv.unset_path(DATA, "nope.x")[1] is False


def test_parse_value():
    assert cv.parse_value("true", STR_LEAF) is True and cv.parse_value("12", STR_LEAF) == 12
    assert cv.parse_value("null", STR_LEAF) is None
    assert cv.parse_value("src, tools", LIST_LEAF) == ["src", "tools"]
    assert cv.parse_value("[a, b]", LIST_LEAF) == ["a", "b"]
    assert cv.parse_value("src", LIST_LEAF) == ["src"] and cv.parse_value("", LIST_LEAF) == []


def test_classify_sources():
    effective = {"llm": {"model": "m", "provider": "groq"}, "index": {"include": ["src"]}}
    assert cv.classify(effective, {"llm": {"model": "m"}}, {"index": {"include": ["src"]}}) == {
        "llm.model": "repo", "llm.provider": "default", "index.include": "user",
    }


def test_user_only_keys():
    assert ct.is_user_only("llm.base_url") and ct.is_user_only("egress.offline")
    assert not ct.is_user_only("llm.model") and not ct.is_user_only("index.max_files")


def test_suggest_close_matches():
    assert cv.suggest("index.max_file", ["index.max_files", "llm.model"]) == ["index.max_files"]


def test_write_user_is_private_and_roundtrips(tmp_path, monkeypatch):
    monkeypatch.setenv(ct.USER_CONFIG_ENV, str(tmp_path / "c" / "config.yaml"))
    path = cv.write_user({"index": {"max_files": 5}})
    assert cv.read_user() == {"index": {"max_files": 5}} and path.read_text().startswith("# Managed")
    if path.parent.exists() and hasattr(stat, "S_IMODE"):
        import os

        if os.name == "posix":
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
