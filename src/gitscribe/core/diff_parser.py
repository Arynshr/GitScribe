"""
Deterministic node: extracts and filters git diff.
"""
import os
import re
from pathlib import Path

import pathspec

from gitscribe.core import proc
from gitscribe.core.state import GitScribeState

# fallback patterns used only if no .gitignore exists / repo has none of these listed
DEFAULT_IGNORE_PATTERNS = ["*.lock", "package-lock.json", "*.min.js", "poetry.lock"]


class GitCommandError(RuntimeError):
    """Raised when a required git command fails — no origin/main, shallow
    clone, detached HEAD with no upstream, fork PR, etc. 
    """


def load_ignore_spec(repo_root: str = ".", extra_patterns: list[str] | None = None) -> pathspec.PathSpec:
    """Build a gitignore-aware matcher from .gitignore + config-supplied extras."""
    gitignore_path = Path(repo_root) / ".gitignore"
    lines = []
    if gitignore_path.exists():
        lines = gitignore_path.read_text().splitlines()

    if extra_patterns:
        lines.extend(extra_patterns)
    if not lines:
        lines = DEFAULT_IGNORE_PATTERNS

    return pathspec.PathSpec.from_lines("gitignore", lines)


def _run_git(args: list[str], cwd: str | Path | None = None) -> str:
    """`cwd` lets callers run git against a different working tree (e.g. a
    disposable merge-preview worktree) without a second git-wrapper existing
    elsewhere in the codebase.

    Goes through core.proc: argv list, timeout, UTF-8 decode with replacement
    (non-UTF-8 file content must not crash the caller).
    """
    result = proc.run(["git", *args], cwd=cwd)
    if not result.ok:
        raise GitCommandError(
            f"`git {' '.join(args)}` failed: {result.stderr_tail.strip() or result.status}"
        )
    return result.stdout


_BAD_REF_CHARS = re.compile(r"[\x00-\x20\x7f\\]")


def _validate_ref(ref: str, what: str) -> str:
    """Refs reach git as part of a revision argument. A leading '-' would be
    parsed as an option (security R2); control chars/space never occur in refs."""
    if not ref or ref.startswith("-") or _BAD_REF_CHARS.search(ref):
        raise GitCommandError(f"invalid {what} ref: {ref!r}")
    return ref


def get_raw_diff(
    base: str = "origin/main",
    head: str = "HEAD",
    paths: list[str] | None = None,
    scope: str = "range",
) -> str:
    """`scope`: "range" (default, committed `base...head`), "staged" (index vs
    HEAD) or "working" (working tree vs HEAD) - the last two cover work that
    isn't committed yet.

    `paths`, when given, scopes the diff to those files only (`git diff -- <paths>`).

    Used to re-fetch a minimal diff after a file selection has been resolved,
    so downstream stages (esp. the AI review prompt) aren't paying token cost
    for files outside the selected scope.
    """
    if scope == "staged":
        args = ["diff", "--cached"]
    elif scope == "working":
        args = ["diff", "HEAD"]
    else:
        args = ["diff", f"{_validate_ref(base, 'base')}...{_validate_ref(head, 'head')}"]
    if paths:
        args.append("--")
        args.extend(paths)
    return _run_git(args)


def get_commit_messages(base: str = "origin/main", head: str = "HEAD") -> list[str]:
    output = _run_git(
        ["log", f"{_validate_ref(base, 'base')}..{_validate_ref(head, 'head')}", "--pretty=format:%s"]
    )
    return [line for line in output.splitlines() if line.strip()]


def filter_ignored_files(files: list[str], spec: pathspec.PathSpec) -> list[str]:
    return [f for f in files if not spec.match_file(f)]


_C_ESCAPES = {"n": 10, "t": 9, "r": 13, "a": 7, "b": 8, "f": 12, "v": 11, '"': 34, "\\": 92}


def _unquote_c(token: str) -> str:
    """Decode a git C-quoted path ("..."): octal and simple escapes; bytes are
    mapped back with the filesystem encoding so the path round-trips."""
    body, out, i = token[1:-1], bytearray(), 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt in "01234567":
                j = i + 1
                while j < len(body) and j < i + 4 and body[j] in "01234567":
                    j += 1
                out.append(int(body[i + 1 : j], 8) & 0xFF)
                i = j
                continue
            out.append(_C_ESCAPES.get(nxt, ord(nxt)))
            i += 2
            continue
        out.extend(ch.encode("utf-8"))
        i += 1
    return os.fsdecode(bytes(out))


def _split_quoted_pair(rest: str) -> list[str]:
    tokens, i = [], 0
    while i < len(rest):
        if rest[i] == '"':
            j = i + 1
            while j < len(rest) and not (rest[j] == '"' and rest[j - 1] != "\\"):
                j += 1
            tokens.append(rest[i : j + 1])
            i = j + 2
        else:
            j = rest.find(" ", i)
            j = len(rest) if j == -1 else j
            tokens.append(rest[i:j])
            i = j + 1
    return tokens


def _path_from_diff_header(rest: str) -> str | None:
    """`rest` is what follows 'diff --git '. Returns the b-side path."""
    if '"' in rest:
        toks = _split_quoted_pair(rest)
        if len(toks) == 2:
            b = _unquote_c(toks[1]) if toks[1].startswith('"') else toks[1]
            return b[2:] if b.startswith("b/") else b
    n = (len(rest) - 5) // 2  # unrenamed: "a/<p> b/<p>"
    if (len(rest) - 5) % 2 == 0 and n > 0 and rest[:2] == "a/" and rest[2 + n : 5 + n] == " b/" and rest[2 : 2 + n] == rest[5 + n :]:
        return rest[5 + n :]
    idx = rest.rfind(" b/")  # renames/copies: best effort
    return rest[idx + 3 :] if idx != -1 else None


def extract_files_changed(diff_text: str) -> list[str]:
    files = []
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            path = _path_from_diff_header(line[len("diff --git ") :])
            if path:
                files.append(path)
    return files


def diff_parser_node(state: GitScribeState, cfg: dict) -> dict:
    """LangGraph node: returns partial update with raw_diff, commit_messages, files_changed.
    """
    raw_diff = state.raw_diff or get_raw_diff()
    commit_messages = state.commit_messages or get_commit_messages()

    files = extract_files_changed(raw_diff)
    spec = load_ignore_spec(extra_patterns=cfg.get("ignore_patterns", []))
    files = filter_ignored_files(files, spec)

    return {
        "raw_diff": raw_diff,
        "commit_messages": commit_messages,
        "files_changed": files,
        "status": "pending",
    }
