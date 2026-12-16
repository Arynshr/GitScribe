from __future__ import annotations

import os
import re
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


# --- chaining into a hook GitScribe did not create (security.md R5, harness H13) ------------------
#
# A foreign hook is never overwritten and its body is never edited. A self-contained, delimited
# block is inserted right after its shebang; uninstalling removes exactly that block. The block
# runs first and is bounded and fail-open in the same way as the generated hooks: only exit 10
# (a configured policy block) blocks. For pre-push the ref list on stdin is captured, given to
# GitScribe and then restored, so the foreign hook still receives it. Only POSIX-shell hooks can be
# chained; a hook in another language is refused with an explanation instead of being corrupted.

CHAIN_BEGIN = "# >>> gitscribe chained hook >>> (managed block: removed by `gitscribe verify --uninstall-hook`)"
CHAIN_END = "# <<< gitscribe chained hook <<<"

# hook name -> (reads refs on stdin, precondition shell test or None, shell word lists to run)
_CHAIN_SPECS: dict[str, tuple[bool, str | None, tuple[str, ...]]] = {
    "pre-push": (True, None, ("gitscribe pre-push", PRE_PUSH_VERIFY_CALL)),
    "pre-merge-commit": (False, "[ -f .git/MERGE_HEAD ]", ("gitscribe merge-check", PRE_MERGE_VERIFY_CALL)),
    "post-merge": (False, None, ('gitscribe post-merge --ff="$1"',)),
    "commit-msg": (False, None, ('gitscribe commit-msg "$1"',)),
}

_SHELL_SHEBANG = re.compile(r"^#!\s*(?:/usr/bin/env\s+(?:-S\s+)?|\S*/)?(?:ba|da|z|k|a)?sh\b")


def _chain_block(hook_name: str) -> str:
    reads_stdin, precondition, commands = _CHAIN_SPECS[hook_name]
    lines = [
        CHAIN_BEGIN,
        _version_marker(),
        'if [ -z "${GITSCRIBE_HOOK_INNER:-}" ] && command -v gitscribe >/dev/null 2>&1'
        + (f" && {precondition}" if precondition else "")
        + "; then",
        "  gs_run() {",
        '    GITSCRIBE_HOOK_INNER=1 "$@" <"$gs_src" &',
        "    gs_pid=$!",
        '    ( sleep "${GITSCRIBE_HOOK_TIMEOUT:-60}" && kill -TERM "$gs_pid" ) >/dev/null 2>&1 &',
        "    gs_wd=$!",
        "    gs_rc=0",
        '    wait "$gs_pid" || gs_rc=$?',
        '    kill "$gs_wd" >/dev/null 2>&1 || true',
        '    if [ "$gs_rc" -eq 10 ]; then return 10; fi',
        '    if [ "$gs_rc" -ne 0 ]; then echo "gitscribe: hook infrastructure error (exit $gs_rc); not blocking" >&2; fi',
        "    return 0",
        "  }",
        "  gs_src=/dev/null",
        '  gs_in=""',
    ]
    if reads_stdin:
        lines += [
            '  gs_in=$(mktemp 2>/dev/null) || gs_in=""',
            '  if [ -n "$gs_in" ]; then',
            '    if cat > "$gs_in"; then gs_src="$gs_in"; else gs_in=""; fi',
            "  fi",
        ]
    for command in commands:
        lines.append(f"  gs_run {command} || exit 10")
    lines += ['  if [ -n "$gs_in" ]; then exec <"$gs_in"; rm -f "$gs_in"; fi']
    lines += ["  unset -f gs_run 2>/dev/null || true", "fi", CHAIN_END]
    return "\n".join(lines) + "\n"


def _split_shebang(text: str) -> tuple[str, str]:
    if text.startswith("#!"):
        first, _, rest = text.partition("\n")
        return first + "\n", rest
    return "", text


def _chain_block_span(text: str) -> tuple[int, int] | None:
    start = text.find("# >>> gitscribe chained hook >>>")
    if start < 0:
        return None
    end_marker = text.find(CHAIN_END, start)
    if end_marker < 0:
        return None
    end = text.find("\n", end_marker)
    return start, (len(text) if end < 0 else end + 1)


def _chain_into(hook: Path, hook_name: str, existing: str) -> str:
    span = _chain_block_span(existing)
    block = _chain_block(hook_name)
    if span is not None:  # already chained: refresh the block if it is stale
        current = existing[span[0] : span[1]]
        if current == block:
            return "already chained (current)"
        hook.write_text(existing[: span[0]] + block + existing[span[1] :], encoding="utf-8")
        _make_executable(hook)
        return "upgraded (chained block refreshed)"

    shebang, rest = _split_shebang(existing)
    if shebang and not _SHELL_SHEBANG.match(shebang):
        raise RuntimeError(
            f"existing {hook_name} hook is not a POSIX shell script ({shebang.strip()}): {hook}; "
            "it cannot be chained safely and will not be modified. Call "
            f"`{_CHAIN_SPECS[hook_name][2][-1]}` from it yourself."
        )
    backup = hook.with_name(f"{hook.name}.pre-gitscribe")
    if not backup.exists():
        backup.write_text(existing, encoding="utf-8")
    hook.write_text(shebang + block + rest, encoding="utf-8")
    _make_executable(hook)
    return "chained into the existing hook (its content is unchanged)"


def _make_executable(hook: Path) -> None:
    if os.name == "posix":
        hook.chmod(hook.stat().st_mode | stat.S_IEXEC)


def chain_foreign_hook(hook_name: str, repo_root: str = ".") -> str:
    """Public entry for `gitscribe init`: chain GitScribe into an existing hook (or install the
    plain hook when none exists). Raises RuntimeError for a hook that cannot be chained safely."""
    if hook_name not in _CHAIN_SPECS:
        raise ValueError(f"unknown hook: {hook_name}")
    hook = _hooks_dir(repo_root) / hook_name
    if not hook.exists():
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text(INIT_HOOK_TEXTS[hook_name], encoding="utf-8")
        _make_executable(hook)
        return "installed"
    return _chain_into(hook, hook_name, hook.read_text(encoding="utf-8"))


def _uninstall_chained(hook: Path, existing: str) -> str | None:
    span = _chain_block_span(existing)
    if span is None:
        return None
    hook.write_text(existing[: span[0]] + existing[span[1] :], encoding="utf-8")
    return "removed (chained block; the original hook content is unchanged)"


def _install_hook(
    hook_name: str,
    hook_text: str,
    verify_call: str,
    legacy_markers: tuple[str, ...],
    repo_root: str,
    chain: bool = True,
) -> str:
    hook = _hooks_dir(repo_root) / hook_name
    hook.parent.mkdir(parents=True, exist_ok=True)

    if hook.exists():
        existing = hook.read_text(encoding="utf-8")
        if _chain_block_span(existing) is not None:
            return _chain_into(hook, hook_name, existing)
        installed_version = _installed_version(existing)

        if installed_version == 3 and (upgraded := _upgrade_v3(existing)) is not None:
            hook.write_text(upgraded, encoding="utf-8")
            if os.name == "posix":
                hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
            return "upgraded (exit-code policy v4)"

        if verify_call in existing and installed_version == HOOK_VERSION:
            return "already installed (current)"

        if not any(marker in existing for marker in legacy_markers):
            if chain:
                return _chain_into(hook, hook_name, existing)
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

    chained = _uninstall_chained(hook, hook.read_text(encoding="utf-8"))
    if chained is not None:
        return chained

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


def install_pre_push_hook(repo_root: str = ".", chain: bool = True) -> str:
    """Install the pre-push hook. An existing hook GitScribe did not create is never overwritten:
    it is chained into (default) or, with chain=False, refused with RuntimeError."""
    return _install_hook(
        "pre-push",
        PRE_PUSH_HOOK_TEXT,
        verify_call=PRE_PUSH_VERIFY_CALL,
        legacy_markers=("gitscribe pre-push", "gitscribe verify"),
        repo_root=repo_root,
        chain=chain,
    )


def install_pre_merge_hook(repo_root: str = ".", chain: bool = True) -> str:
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
        chain=chain,
    )


def uninstall_pre_push_hook(repo_root: str = ".") -> str:
    return _uninstall_hook("pre-push", PRE_PUSH_VERIFY_CALL, repo_root=repo_root)


def uninstall_pre_merge_hook(repo_root: str = ".") -> str:
    return _uninstall_hook("pre-merge-commit", PRE_MERGE_VERIFY_CALL, repo_root=repo_root)
