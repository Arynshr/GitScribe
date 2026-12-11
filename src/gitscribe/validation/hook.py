from __future__ import annotations

import os
import stat
from pathlib import Path

from gitscribe.core import proc

# Version marker embedded as a comment in installed hooks. Bump this
# whenever PRE_PUSH_HOOK_TEXT/PRE_MERGE_HOOK_TEXT's *content* changes in a
# way that matters (e.g. the --sandboxed drift fixed previously). Without
# a marker, an already-installed hook's text is frozen forever - the
# append-idempotency check only ever looks for "is our command present at
# all", so a future template change would silently never reach existing
# installs. With it, _install_hook() can tell "installed, current" apart
# from "installed, stale" and re-append the corrected command instead of
# treating the stale hook as done.
HOOK_VERSION = 4

PRE_PUSH_VERIFY_CALL = "gitscribe verify --pre-push --sandboxed"
PRE_MERGE_VERIFY_CALL = "gitscribe verify --pre-merge --sandboxed"

_VERSION_MARKER = "# gitscribe-hook-version: {version}"


def _version_marker(version: int = HOOK_VERSION) -> str:
    return _VERSION_MARKER.format(version=version)


# Fail-open guard (hardline 4): the real hook body re-runs itself under a
# wall-clock bound. Only exit 10 (ExitCode.POLICY_BLOCK: a configured policy
# verdict) blocks; every other non-zero exit (timeout, killed, not found,
# crash, bad config, exit 1) is an infrastructure error: warn and exit 0.
# stdin is forwarded via fd 3 (a plain `<&0` on an async command would dup the
# shell's default /dev/null): `gitscribe verify --pre-push` reads ref updates from it.
_FAIL_OPEN_GUARD = """if [ -z "${GITSCRIBE_HOOK_INNER:-}" ]; then
  exec 3<&0
  GITSCRIBE_HOOK_INNER=1 "$0" "$@" <&3 3<&- &
  gs_pid=$!
  exec 3<&-
  ( sleep "${GITSCRIBE_HOOK_TIMEOUT:-60}" && kill -TERM "$gs_pid" ) >/dev/null 2>&1 &
  gs_wd=$!
  wait "$gs_pid"
  gs_rc=$?
  kill "$gs_wd" >/dev/null 2>&1 || true
  case "$gs_rc" in
    0) exit 0 ;;
    10) exit 10 ;;
    *)
      echo "gitscribe: hook infrastructure error (exit $gs_rc); not blocking" >&2
      exit 0 ;;
  esac
fi"""

# Hook bodies run each GitScribe command and stop only on a policy block (10);
# any other failure of the risk check must not skip the verify call after it.
_ALLOW_POLICY = "|| { [ $? -eq 10 ] && exit 10; }"

# The guard shipped in hook version 3 (blocked on any exit not in the infra list).
# Kept verbatim so installed v3 hooks can be upgraded in place.
_GUARD_V3 = """if [ -z "${GITSCRIBE_HOOK_INNER:-}" ]; then
  exec 3<&0
  GITSCRIBE_HOOK_INNER=1 "$0" "$@" <&3 3<&- &
  gs_pid=$!
  exec 3<&-
  ( sleep "${GITSCRIBE_HOOK_TIMEOUT:-60}" && kill -TERM "$gs_pid" ) >/dev/null 2>&1 &
  gs_wd=$!
  wait "$gs_pid"
  gs_rc=$?
  kill "$gs_wd" >/dev/null 2>&1 || true
  case "$gs_rc" in
    0) exit 0 ;;
    124|126|127|129|13[0-9]|14[0-9])
      echo "gitscribe: hook infrastructure error (exit $gs_rc); not blocking" >&2
      exit 0 ;;
    *) exit "$gs_rc" ;;
  esac
fi"""

PRE_PUSH_HOOK_TEXT = f"""#!/bin/sh
{_version_marker()}
{_FAIL_OPEN_GUARD}
set -u
command -v gitscribe >/dev/null 2>&1 || {{ echo "gitscribe: not on PATH; skipping hook" >&2; exit 0; }}
gitscribe pre-push {_ALLOW_POLICY}
{PRE_PUSH_VERIFY_CALL}
exit $?
"""

PRE_MERGE_HOOK_TEXT = f"""#!/usr/bin/env bash
{_version_marker()}
{_FAIL_OPEN_GUARD}
set -uo pipefail
command -v gitscribe >/dev/null 2>&1 || exit 0
[ -f .git/MERGE_HEAD ] || exit 0
gitscribe merge-check {_ALLOW_POLICY}
{PRE_MERGE_VERIFY_CALL}
exit $?
"""

POST_MERGE_HOOK_TEXT = f"""#!/usr/bin/env bash
{_version_marker()}
{_FAIL_OPEN_GUARD}
set -uo pipefail
command -v gitscribe >/dev/null 2>&1 || exit 0
gitscribe post-merge --ff="$1"
exit 0
"""

COMMIT_MSG_HOOK_TEXT = f"""#!/usr/bin/env bash
{_version_marker()}
{_FAIL_OPEN_GUARD}
set -uo pipefail
command -v gitscribe >/dev/null 2>&1 || exit 0
gitscribe commit-msg "$1"
exit $?
"""

# What `gitscribe init` installs (src/gitscribe/hooks/<name>.sh is a checked-in copy;
# tests/harness/test_hook_templates.py fails if the two drift).
INIT_HOOK_TEXTS = {
    "pre-push": PRE_PUSH_HOOK_TEXT,
    "pre-merge-commit": PRE_MERGE_HOOK_TEXT,
    "post-merge": POST_MERGE_HOOK_TEXT,
    "commit-msg": COMMIT_MSG_HOOK_TEXT,
}

# Backward-compat alias for any existing callers/imports of the old name.
HOOK_TEXT = PRE_PUSH_HOOK_TEXT


def _hooks_dir(repo_root: str) -> Path:
    """`<root>/.git/hooks`, except in worktrees/submodules where `.git` is a file:
    there ask git for the real hooks path."""
    root = Path(repo_root)
    dot_git = root / ".git"
    if dot_git.is_file():
        res = proc.run(["git", "rev-parse", "--git-path", "hooks"], cwd=root, timeout=10)
        if res.ok and res.stdout.strip():
            hooks = Path(res.stdout.strip())
            return hooks if hooks.is_absolute() else root / hooks
    return dot_git / "hooks"


def _installed_version(existing: str) -> int | None:
    """Returns the hook-version marker found in an installed hook's text,
    or None if the hook predates versioning entirely (installed before
    this marker existed) or wasn't installed by GitScribe.
    """
    for line in existing.splitlines():
        line = line.strip()
        if line.startswith("# gitscribe-hook-version:"):
            try:
                return int(line.rsplit(":", 1)[1].strip())
            except ValueError:
                return None
    return None


def _upgrade_v3(existing: str) -> str | None:
    """Patch a hook installed at version 3 to the version-4 exit-code policy,
    preserving any other content in the file. None if it isn't a v3 GitScribe hook."""
    if _GUARD_V3 not in existing:
        return None
    out = existing.replace(_GUARD_V3, _FAIL_OPEN_GUARD)
    out = out.replace(_version_marker(3), _version_marker(HOOK_VERSION))
    out = out.replace("\nset -eu\n", "\nset -u\n")
    for command in ("gitscribe pre-push", "gitscribe merge-check"):
        out = out.replace(f"\n{command}\n", f"\n{command} {_ALLOW_POLICY}\n")
    return out


def _install_hook(
    hook_name: str,
    hook_text: str,
    verify_call: str,
    legacy_markers: tuple[str, ...],
    repo_root: str,
) -> str:
    hook = _hooks_dir(repo_root) / hook_name
    hook.parent.mkdir(parents=True, exist_ok=True)

    if hook.exists():
        existing = hook.read_text(encoding="utf-8")
        installed_version = _installed_version(existing)

        if installed_version == 3 and (upgraded := _upgrade_v3(existing)) is not None:
            hook.write_text(upgraded, encoding="utf-8")
            if os.name == "posix":
                hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
            return "upgraded (exit-code policy v4)"

        if verify_call in existing and installed_version == HOOK_VERSION:
            return "already installed (current)"

        if not any(marker in existing for marker in legacy_markers):
            raise RuntimeError(
                f"existing {hook_name} hook was not created by GitScribe: "
                f"{hook}; refusing to overwrite it"
            )

        if verify_call in existing and installed_version is None:
            # Correct command, but predates version-marker tracking -
            # backfill the marker without re-appending a duplicate call.
            hook.write_text(
                existing.rstrip("\n") + f"\n{_version_marker()}\n",
                encoding="utf-8",
            )
        else:
            # Append rather than replace: an existing GitScribe call (the
            # legacy risk-classifier soft gate) must keep running
            # alongside the new validation gate, not be dropped by it.
            # Includes the version marker so a *future* template change
            # can detect this install as stale and upgrade it the same
            # way, instead of the drift this replaced silently recurring.
            #
            # Caveat: if the existing content has an older, differently
            # *worded* verify call (e.g. missing --sandboxed from before
            # that was fixed), that stale line runs first and - under
            # `set -e`/`pipefail` - can abort the hook before reaching the
            # newly appended line. Delete the hook file and re-run
            # `gitscribe verify --install-hook` for a clean rewrite in
            # that case rather than relying on this append path.
            hook.write_text(
                existing.rstrip("\n") + f"\n{verify_call}\n{_version_marker()}\n",
                encoding="utf-8",
            )
    else:
        hook.write_text(hook_text, encoding="utf-8")

    if os.name == "posix":
        hook.chmod(hook.stat().st_mode | stat.S_IEXEC)

    return "installed"


def _uninstall_hook(
    hook_name: str,
    verify_call: str,
    repo_root: str,
) -> str:
    """Removes only the GitScribe-authored line(s) this module added,
    preserving anything else in the hook file (e.g. the legacy
    `gitscribe pre-push`/`gitscribe merge-check` calls installed by
    `gitscribe init`, or content from a hook a human hand-edited further).
    If nothing but GitScribe-authored content remains, removes the file
    entirely rather than leaving a hook that's just a shebang and `exit
    $?` with nothing in between.
    """
    hook = _hooks_dir(repo_root) / hook_name

    if not hook.exists():
        return "not installed"

    lines = hook.read_text(encoding="utf-8").splitlines()
    kept = [
        line
        for line in lines
        if line.strip() != verify_call and not line.strip().startswith("# gitscribe-hook-version:")
    ]

    if verify_call not in "\n".join(lines):
        return "not installed"

    meaningful = [
        line
        for line in kept
        if line.strip()
        and not line.strip().startswith("#!")
        and line.strip()
        not in ("exit $?", "set -eu", "set -u", "set -uo pipefail", "[ -f .git/MERGE_HEAD ] || exit 0")
        and not line.strip().startswith("command -v gitscribe")
    ]

    if not meaningful:
        hook.unlink()
        return "removed (hook file deleted, nothing else was in it)"

    hook.write_text("\n".join(kept) + "\n", encoding="utf-8")
    return "removed (other hook content preserved)"


def install_pre_push_hook(repo_root: str = ".") -> str:
    return _install_hook(
        "pre-push",
        PRE_PUSH_HOOK_TEXT,
        verify_call=PRE_PUSH_VERIFY_CALL,
        legacy_markers=("gitscribe pre-push", "gitscribe verify"),
        repo_root=repo_root,
    )


def install_pre_merge_hook(repo_root: str = ".") -> str:
    """Mirrors install_pre_push_hook for the pre-merge-commit hook, so the
    validation layer's push and merge triggers are installed the same way
    and stay in sync (see PRE_MERGE_VERIFY_CALL above).
    """
    return _install_hook(
        "pre-merge-commit",
        PRE_MERGE_HOOK_TEXT,
        verify_call=PRE_MERGE_VERIFY_CALL,
        legacy_markers=("gitscribe merge-check", "gitscribe verify"),
        repo_root=repo_root,
    )


def uninstall_pre_push_hook(repo_root: str = ".") -> str:
    return _uninstall_hook("pre-push", PRE_PUSH_VERIFY_CALL, repo_root=repo_root)


def uninstall_pre_merge_hook(repo_root: str = ".") -> str:
    return _uninstall_hook("pre-merge-commit", PRE_MERGE_VERIFY_CALL, repo_root=repo_root)
