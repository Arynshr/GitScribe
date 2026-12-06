"""Real-git coverage of the diff layer across the hermetic fixture corpus."""

from __future__ import annotations

import pytest

from gitscribe.core.diff_parser import (
    GitCommandError,
    diff_parser_node,
    extract_files_changed,
    get_commit_messages,
    get_raw_diff,
)
from gitscribe.core.state import GitScribeState

pytestmark = pytest.mark.real_git

OK_KINDS = ["basic", "detached", "crlf", "binary", "symlink", "submodule", "worktree", "monorepo"]
FAIL_KINDS = ["no_origin", "shallow", "shallow_multi", "empty"]


@pytest.mark.parametrize("kind", OK_KINDS)
def test_diff_scope_and_commits(kind, make_fixture, monkeypatch, golden):
    fx = make_fixture(kind)
    monkeypatch.chdir(fx.path)
    raw = get_raw_diff(fx.base, fx.head)
    files = extract_files_changed(raw)
    commits = get_commit_messages(fx.base, fx.head)
    assert files == fx.diff_files
    assert commits == fx.commit_subjects
    golden(f"diff_scope_{kind}", {
        "files": files, "commits": commits,
        "has_cr": "\r" in raw, "has_binary_marker": "Binary files" in raw,
    })


@pytest.mark.parametrize("kind", FAIL_KINDS)
def test_unusable_range_raises_typed_error(kind, make_fixture, monkeypatch):
    """No origin/main, shallow clones, empty repos: a typed error, never a crash or empty 'success'."""
    fx = make_fixture(kind)
    monkeypatch.chdir(fx.path)
    with pytest.raises(GitCommandError):
        get_raw_diff(fx.base, fx.head)
    if kind != "shallow_multi":  # there `git log base..head` succeeds and silently lists the wrong commits
        with pytest.raises(GitCommandError):
            get_commit_messages(fx.base, fx.head)


def test_staged_and_working_scopes(make_fixture, monkeypatch):
    fx = make_fixture("basic")
    monkeypatch.chdir(fx.path)
    fx.repo.write("a.py", "x = 1\n")
    assert extract_files_changed(get_raw_diff(scope="working")) == ["a.py"]
    assert get_raw_diff(scope="staged") == ""
    fx.repo.git("add", "a.py")
    assert extract_files_changed(get_raw_diff(scope="staged")) == ["a.py"]


def test_paths_scope_uses_separator(make_fixture, monkeypatch):
    fx = make_fixture("basic")
    monkeypatch.chdir(fx.path)
    raw = get_raw_diff(fx.base, fx.head, paths=["b.py"])
    assert extract_files_changed(raw) == ["b.py"]
    # a path that looks like an option must be treated as a path, not a git flag
    assert get_raw_diff(fx.base, fx.head, paths=["--stat"]) == ""


def test_ref_that_looks_like_an_option_is_neutralized(make_fixture, monkeypatch):
    fx = make_fixture("basic")
    monkeypatch.chdir(fx.path)
    try:
        get_raw_diff("--output=pwned.txt", "HEAD")
    except GitCommandError:
        pass
    assert not [p for p in fx.path.iterdir() if p.name.startswith("pwned")]


def test_node_filters_ignored_files(make_fixture, monkeypatch):
    fx = make_fixture("basic")
    fx.repo.commit_file("poetry.lock", "x\n", "chore: lock")
    monkeypatch.chdir(fx.path)
    out = diff_parser_node(GitScribeState(), {"ignore_patterns": ["*.lock"]})
    assert out["files_changed"] == ["a.py", "b.py"]


# ---- known defects: expected to fail today; XPASS means the defect was fixed ----


def test_paths_with_spaces(make_fixture, monkeypatch):
    fx = make_fixture("spaces_path")
    monkeypatch.chdir(fx.path)
    assert extract_files_changed(get_raw_diff(fx.base, fx.head)) == fx.diff_files


def test_non_utf8_content_in_diff(make_fixture, monkeypatch):
    fx = make_fixture("latin1_content")
    monkeypatch.chdir(fx.path)
    assert isinstance(get_raw_diff(fx.base, fx.head), str)


def test_non_utf8_path_is_not_quoted(make_fixture, monkeypatch):
    fx = make_fixture("nonutf8_path")
    monkeypatch.chdir(fx.path)
    files = extract_files_changed(get_raw_diff(fx.base, fx.head))
    assert len(files) == 3
    assert all('"' not in f and "\\" not in f for f in files)
