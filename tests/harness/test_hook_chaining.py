"""H13: GitScribe chains into a hook it did not create without touching that hook's content.

The hook script is executed directly the way git runs it (arguments + refs on stdin), so these
tests do not depend on a push round trip. Requires a POSIX sh."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess  # noqa: S404
import sys

import pytest

from gitscribe.validation.hook import (
    CHAIN_BEGIN,
    chain_foreign_hook,
    install_pre_merge_hook,
    install_pre_push_hook,
    uninstall_pre_merge_hook,
    uninstall_pre_push_hook,
)

pytestmark = [
    pytest.mark.real_git,
    pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sh"), reason="needs POSIX sh"),
]

REFS = "refs/heads/feature aaa refs/heads/feature 000\n"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / ".git" / "hooks").mkdir(parents=True)
    (tmp_path / "bin").mkdir()
    return tmp_path


def _write(path, text):
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def _foreign_pre_push(repo, exit_code=0):
    log = repo / "log"
    body = f"#!/bin/sh\necho FOREIGN >> {log}\ncat >> {log}\nexit {exit_code}\n"
    return _write(repo / ".git" / "hooks" / "pre-push", body), log


def _stub_gitscribe(repo, log, exit_code=0, body=None):
    script = body or f'echo "GS $* stdin=$(cat | tr "\\n" "|")" >> {log}\nexit {exit_code}'
    _write(repo / "bin" / "gitscribe", f"#!/bin/sh\n{script}\n")


def _run_hook(repo, name="pre-push", args=("up", "url"), stdin=REFS, extra_env=None, timeout=30):
    env = {
        "PATH": os.pathsep.join([str(repo / "bin"), *{os.path.dirname(shutil.which(t)) for t in ("sh", "cat", "tr", "sleep", "mktemp", "rm")}]),
        **(extra_env or {}),
    }
    return subprocess.run(  # noqa: S603
        [str(repo / ".git" / "hooks" / name), *args],
        input=stdin, text=True, env=env, cwd=repo, capture_output=True, timeout=timeout, check=False,
    )


def test_chain_keeps_foreign_content_byte_for_byte_and_uninstall_restores(repo):
    hook, _ = _foreign_pre_push(repo)
    original = hook.read_text()
    assert "chained" in install_pre_push_hook(str(repo))
    text = hook.read_text()
    assert CHAIN_BEGIN in text and text.startswith("#!/bin/sh\n")
    assert (repo / ".git" / "hooks" / "pre-push.pre-gitscribe").read_text() == original
    assert "removed" in uninstall_pre_push_hook(str(repo))
    assert hook.read_text() == original


def test_install_chained_is_idempotent(repo):
    hook, _ = _foreign_pre_push(repo)
    install_pre_push_hook(str(repo))
    first = hook.read_text()
    assert "already chained" in install_pre_push_hook(str(repo))
    assert hook.read_text() == first


def test_refs_reach_gitscribe_and_are_restored_for_the_foreign_hook(repo):
    _, log = _foreign_pre_push(repo)
    _stub_gitscribe(repo, log)
    install_pre_push_hook(str(repo))
    res = _run_hook(repo)
    assert res.returncode == 0
    lines = log.read_text().splitlines()
    assert lines[0].startswith("GS pre-push") and "refs/heads/feature" in lines[0]
    assert lines[1].startswith("GS verify --pre-push") and "refs/heads/feature" in lines[1]
    assert lines[2] == "FOREIGN" and lines[3] == REFS.strip()


def test_policy_block_exit_10_blocks_before_the_foreign_hook(repo):
    _, log = _foreign_pre_push(repo)
    _stub_gitscribe(repo, log, exit_code=10)
    install_pre_push_hook(str(repo))
    assert _run_hook(repo).returncode == 10
    assert "FOREIGN" not in log.read_text()


@pytest.mark.parametrize("code", [1, 2, 7, 127])
def test_infrastructure_errors_fail_open(repo, code):
    _, log = _foreign_pre_push(repo)
    _stub_gitscribe(repo, log, exit_code=code)
    install_pre_push_hook(str(repo))
    res = _run_hook(repo)
    assert res.returncode == 0 and "not blocking" in res.stderr
    assert "FOREIGN" in log.read_text()


def test_missing_gitscribe_is_skipped(repo):
    _, log = _foreign_pre_push(repo)
    install_pre_push_hook(str(repo))
    assert _run_hook(repo).returncode == 0
    assert log.read_text().startswith("FOREIGN")


def test_foreign_hook_exit_code_is_preserved(repo):
    _, log = _foreign_pre_push(repo, exit_code=3)
    _stub_gitscribe(repo, log)
    install_pre_push_hook(str(repo))
    assert _run_hook(repo).returncode == 3


def test_hung_gitscribe_is_time_bounded(repo):
    _, log = _foreign_pre_push(repo)
    _stub_gitscribe(repo, log, body="exec sleep 30")
    install_pre_push_hook(str(repo))
    res = _run_hook(repo, extra_env={"GITSCRIBE_HOOK_TIMEOUT": "1"}, timeout=15)
    assert res.returncode == 0 and "FOREIGN" in log.read_text()


def test_errexit_shebang_does_not_break_fail_open(repo):
    hook, log = _foreign_pre_push(repo)
    hook.write_text(hook.read_text().replace("#!/bin/sh\n", "#!/bin/sh -e\n", 1))
    _stub_gitscribe(repo, log, exit_code=7)
    install_pre_push_hook(str(repo))
    assert _run_hook(repo).returncode == 0


def test_non_shell_hook_is_refused_and_untouched(repo):
    hook = _write(repo / ".git" / "hooks" / "pre-merge-commit", "#!/usr/bin/env python3\nprint(1)\n")
    with pytest.raises(RuntimeError, match="not a POSIX shell"):
        install_pre_merge_hook(str(repo))
    assert hook.read_text() == "#!/usr/bin/env python3\nprint(1)\n"


def test_commit_msg_chain_forwards_the_message_path(repo):
    log = repo / "log"
    hook = _write(repo / ".git" / "hooks" / "commit-msg", f'#!/bin/sh\necho "foreign $1" >> {log}\n')
    _stub_gitscribe(repo, log)
    assert "chained" in chain_foreign_hook("commit-msg", str(repo))
    assert _run_hook(repo, "commit-msg", args=("MSGFILE",), stdin="").returncode == 0
    lines = log.read_text().splitlines()
    assert lines[0].startswith("GS commit-msg MSGFILE") and lines[1] == "foreign MSGFILE"
    assert hook.read_text().count(CHAIN_BEGIN) == 1


def test_pre_merge_chain_only_runs_during_a_merge(repo):
    log = repo / "log"
    _write(repo / ".git" / "hooks" / "pre-merge-commit", f"#!/bin/sh\necho FOREIGN >> {log}\n")
    _stub_gitscribe(repo, log)
    install_pre_merge_hook(str(repo))
    _run_hook(repo, "pre-merge-commit", args=(), stdin="")
    assert log.read_text().strip() == "FOREIGN"  # no MERGE_HEAD: GitScribe stays out of the way
    log.unlink()
    (repo / ".git" / "MERGE_HEAD").write_text("abc\n")
    _run_hook(repo, "pre-merge-commit", args=(), stdin="")
    assert "GS merge-check" in log.read_text() and uninstall_pre_merge_hook(str(repo)).startswith("removed")


def test_chain_without_existing_hook_installs_the_plain_hook(repo):
    assert chain_foreign_hook("post-merge", str(repo)) == "installed"
