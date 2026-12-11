"""Hook installer and the generated pre-push hook against real git."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess  # noqa: S404
import sys

import pytest

from gitscribe.validation.hook import (
    PRE_PUSH_VERIFY_CALL,
    install_pre_push_hook,
    uninstall_pre_push_hook,
)

pytestmark = [
    pytest.mark.real_git,
    pytest.mark.skipif(sys.platform == "win32" or not shutil.which("sh"), reason="needs POSIX sh"),
]


def _stub(dirpath, body):
    dirpath.mkdir(exist_ok=True)
    exe = dirpath / "gitscribe"
    exe.write_text(f"#!/bin/sh\n{body}\n")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    return dirpath


def _push(fx, tmp_path, path_dirs, timeout=30, extra_env=None):
    remote = tmp_path / "remote.git"
    if not remote.exists():
        subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True, env=fx.repo.env)  # noqa: S603,S607
        fx.repo.git("remote", "add", "up", remote.as_uri())
    env = {**fx.repo.env, "PATH": os.pathsep.join(path_dirs), **(extra_env or {})}
    return subprocess.run(  # noqa: S603,S607
        ["git", "push", "-q", "up", "feature"], cwd=fx.path, env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout, check=False,
    )


def _system_dirs():
    return sorted({os.path.dirname(shutil.which(t)) for t in ("git", "sh", "sleep")})


def test_foreign_hook_is_never_overwritten(make_fixture):
    fx = make_fixture("basic")
    hook = fx.path / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    original = "#!/bin/sh\n# custom\necho custom\n"
    hook.write_text(original)
    with pytest.raises(RuntimeError):
        install_pre_push_hook(str(fx.path))
    assert hook.read_text() == original


def test_uninstall_keeps_other_hook_content(make_fixture):
    fx = make_fixture("basic")
    hook = fx.path / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho custom\ngitscribe pre-push\n")
    install_pre_push_hook(str(fx.path))
    assert PRE_PUSH_VERIFY_CALL in hook.read_text()
    uninstall_pre_push_hook(str(fx.path))
    after = hook.read_text()
    assert "echo custom" in after and PRE_PUSH_VERIFY_CALL not in after


@pytest.mark.known_defect
@pytest.mark.xfail(strict=False, reason="H13: installer refuses instead of chaining into an existing foreign hook (security R5)")
def test_foreign_hook_is_chained(make_fixture):
    fx = make_fixture("basic")
    hook = fx.path / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho custom\n")
    install_pre_push_hook(str(fx.path))
    text = hook.read_text()
    assert "echo custom" in text and PRE_PUSH_VERIFY_CALL in text


def test_install_is_idempotent(make_fixture):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    first = (fx.path / ".git" / "hooks" / "pre-push").read_text()
    install_pre_push_hook(str(fx.path))
    assert (fx.path / ".git" / "hooks" / "pre-push").read_text() == first


def test_push_succeeds_when_tool_succeeds(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    stub = _stub(tmp_path / "bin_ok", "exit 0")
    assert _push(fx, tmp_path, [str(stub), *_system_dirs()]).returncode == 0


def test_push_not_blocked_when_tool_missing(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    empty = tmp_path / "bin_empty"
    empty.mkdir()
    assert _push(fx, tmp_path, [str(empty), *_system_dirs()]).returncode == 0


def test_hung_tool_is_time_bounded(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    stub = _stub(tmp_path / "bin_hang", "sleep 30")
    try:
        _push(fx, tmp_path, [str(stub), *_system_dirs()], timeout=10,
              extra_env={"GITSCRIBE_HOOK_TIMEOUT": "2"}).check_returncode()
    except subprocess.TimeoutExpired:
        pytest.fail("push still blocked after 10s (bound was 2s)")


def test_install_in_worktree_uses_git_hooks_dir(make_fixture):
    fx = make_fixture("worktree")
    install_pre_push_hook(str(fx.path))
    hooks = fx.repo.git("rev-parse", "--git-path", "hooks").strip()
    assert (fx.path / hooks / "pre-push").exists()


def test_policy_block_still_blocks_push(make_fixture, tmp_path):
    """Only ExitCode.POLICY_BLOCK (10) blocks: the tool's own configured verdict."""
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    stub = _stub(tmp_path / "bin_block", "exit 10")
    assert _push(fx, tmp_path, [str(stub), *_system_dirs()]).returncode != 0


@pytest.mark.parametrize("code", [1, 2, 3])
def test_generic_failure_exit_does_not_block(make_fixture, tmp_path, code):
    """Crash / bad config / usage error exits are infrastructure: warn, exit 0."""
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    stub = _stub(tmp_path / f"bin_fail{code}", f"exit {code}")
    assert _push(fx, tmp_path, [str(stub), *_system_dirs()]).returncode == 0


def test_failed_risk_check_does_not_skip_verify(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    log = tmp_path / "calls.log"
    stub = _stub(
        tmp_path / "bin_rec",
        f'echo "$1" >> "{log}"; if [ "$1" = pre-push ]; then exit 1; fi; exit 0',
    )
    assert _push(fx, tmp_path, [str(stub), *_system_dirs()]).returncode == 0
    assert log.read_text().split() == ["pre-push", "verify"]


def test_v3_hook_is_upgraded_in_place_preserving_foreign_content(make_fixture):
    from gitscribe.validation import hook

    fx = make_fixture("basic")
    v3 = (
        hook.PRE_PUSH_HOOK_TEXT.replace(hook._FAIL_OPEN_GUARD, hook._GUARD_V3)
        .replace(hook._version_marker(), hook._version_marker(3))
        .replace("set -u\n", "set -eu\n")
        .replace(f" {hook._ALLOW_POLICY}", "")
        + "echo foreign-line\n"
    )
    path = fx.path / ".git" / "hooks" / "pre-push"
    path.write_text(v3)
    assert install_pre_push_hook(str(fx.path)).startswith("upgraded")
    text = path.read_text()
    assert "gitscribe-hook-version: 4" in text and "echo foreign-line" in text
    assert "10) exit 10" in text and "set -eu" not in text
    assert text.count(PRE_PUSH_VERIFY_CALL) == 1
    assert install_pre_push_hook(str(fx.path)) == "already installed (current)"


def test_infra_exit_code_does_not_block(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    stub = _stub(tmp_path / "bin_127", "exit 127")
    assert _push(fx, tmp_path, [str(stub), *_system_dirs()]).returncode == 0


def test_hook_forwards_ref_updates_on_stdin(make_fixture, tmp_path):
    fx = make_fixture("basic")
    install_pre_push_hook(str(fx.path))
    out = tmp_path / "stdin.txt"
    stub = _stub(tmp_path / "bin_stdin", 'if [ "$1" = verify ]; then cat > "$STDIN_OUT"; fi; exit 0')
    res = _push(fx, tmp_path, [str(stub), *_system_dirs()], extra_env={"STDIN_OUT": str(out)})
    assert res.returncode == 0
    assert "refs/heads/feature" in out.read_text()
