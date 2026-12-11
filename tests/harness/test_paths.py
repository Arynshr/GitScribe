"""ADR 0008: state lives outside the analyzed repository."""

from __future__ import annotations

import os
import stat

import pytest

from gitscribe.core import paths


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.delenv(paths.STATE_ENV, raising=False)
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "data" / "gitscribe")
    root = tmp_path / "my repo"
    (root / ".git").mkdir(parents=True)
    (root / "pkg" / "deep").mkdir(parents=True)
    return root


def test_state_dir_is_outside_the_repo_and_stable_across_subdirs(repo):
    a, b = paths.state_dir(repo), paths.state_dir(repo / "pkg" / "deep")
    assert a == b
    assert repo not in a.parents and a not in repo.parents
    assert " " not in a.name


def test_distinct_repos_get_distinct_state(repo, tmp_path):
    other = tmp_path / "other"
    (other / ".git").mkdir(parents=True)
    assert paths.state_dir(repo) != paths.state_dir(other)


def test_git_file_marks_a_worktree_root(tmp_path, monkeypatch):
    monkeypatch.delenv(paths.STATE_ENV, raising=False)
    wt = tmp_path / "wt"
    (wt / "sub").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /elsewhere")
    assert paths.repo_root(wt / "sub") == wt.resolve()


def test_env_override_used_as_is(tmp_path, monkeypatch):
    monkeypatch.setenv(paths.STATE_ENV, str(tmp_path / "custom"))
    assert paths.state_dir() == (tmp_path / "custom").resolve()


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_private_dir_and_file_modes(tmp_path):
    d = paths.ensure_private_dir(tmp_path / "state")
    f = d / "x.db"
    f.write_text("x")
    paths.secure_file(f)
    assert stat.S_IMODE(d.stat().st_mode) == 0o700 and stat.S_IMODE(f.stat().st_mode) == 0o600


def test_legacy_migration_copies_once_and_keeps_source(repo):
    legacy = paths.legacy_file("gitscribe.db", start=repo)
    legacy.parent.mkdir()
    legacy.write_bytes(b"memory")
    dest = paths.state_file("gitscribe.db", start=repo)
    assert paths.migrate_legacy("gitscribe.db", dest, start=repo) is True
    assert dest.read_bytes() == b"memory" and legacy.exists()
    dest.write_bytes(b"newer")
    assert paths.migrate_legacy("gitscribe.db", dest, start=repo) is False
    assert dest.read_bytes() == b"newer"


def test_memory_db_migrates_from_legacy_storage(repo, monkeypatch):
    import sqlite3

    from gitscribe.core import memory

    legacy = paths.legacy_file("gitscribe.db", start=repo)
    legacy.parent.mkdir()
    conn = sqlite3.connect(legacy)
    conn.executescript(memory.SCHEMA)
    conn.execute("INSERT INTO prs (branch, title, body) VALUES ('b', 't', 'body')")
    conn.commit()
    conn.close()
    monkeypatch.chdir(repo)
    default = paths.state_file("gitscribe.db")
    monkeypatch.setattr(memory, "_DEFAULT_DB_PATH", default)
    monkeypatch.setattr(memory, "DB_PATH", default)
    assert [r["title"] for r in memory.fetch_recent_prs(5)] == ["t"]
    assert repo not in default.parents
