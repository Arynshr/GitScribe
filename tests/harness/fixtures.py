"""Hermetic fixture repos for the P1 harness (phase.md P1, instructions.md section 6).

Stdlib only. Every repo is built programmatically with real git, no network,
no user/system git config, fixed identities and dates, so results are stable
across machines. Builders never touch anything outside the given root.
"""

from __future__ import annotations

import os
import subprocess  # noqa: S404 - test tooling; argv lists only, no shell
import sys
from dataclasses import dataclass, field
from pathlib import Path

KINDS = (
    "basic", "no_origin", "detached", "shallow", "shallow_multi", "crlf", "binary",
    "symlink", "submodule", "worktree", "monorepo", "empty", "nonutf8_path",
    "spaces_path", "latin1_content",
)

A_PY = "def helper():\n    return 1\n\n\ndef main():\n    return helper()\n"
A_PY_V2 = "def helper():\n    return 2\n\n\ndef main():\n    return helper()\n"
B_PY = "from a import main\n\n\ndef run():\n    return main()\n"
SVC_CORE = "def handle():\n    return util()\n\n\ndef util():\n    return {n}\n"
SVC_API = "def entry():\n    return handle()\n"

BASIC_SUBJECTS = ["fix: tweak helper", "feat: add b module"]  # newest first (git log order)
BASIC_FILES = ["a.py", "b.py"]


class FixtureUnavailable(Exception):
    """This platform cannot build the fixture (e.g. symlinks, non-UTF-8 names)."""


def hermetic_env(home: Path) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    ident = {"NAME": "Fixture", "EMAIL": "fixture@example.invalid"}
    env.update(
        HOME=str(home), USERPROFILE=str(home), XDG_CONFIG_HOME=str(home / ".config"),
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
        GIT_AUTHOR_NAME=ident["NAME"], GIT_AUTHOR_EMAIL=ident["EMAIL"],
        GIT_COMMITTER_NAME=ident["NAME"], GIT_COMMITTER_EMAIL=ident["EMAIL"],
    )
    return env


class _Clock:
    def __init__(self) -> None:
        self.n = 0

    def next(self) -> str:
        self.n += 1
        return f"2024-01-01T{self.n // 3600:02d}:{(self.n // 60) % 60:02d}:{self.n % 60:02d}+0000"


class Repo:
    """Thin real-git wrapper bound to one working tree."""

    def __init__(self, path: Path, env: dict[str, str], clock: _Clock) -> None:
        self.path, self.env, self.clock = path, env, clock

    def git(self, *args: str, check: bool = True, cwd: Path | None = None) -> str:
        p = subprocess.run(  # noqa: S603
            ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
             "-c", "protocol.file.allow=always", *args],
            cwd=cwd or self.path, env=self.env, capture_output=True, check=False,
        )
        if check and p.returncode != 0:
            raise RuntimeError(f"git {args} failed: {p.stderr.decode('utf-8', 'replace')}")
        return p.stdout.decode("utf-8", "replace")

    def write(self, rel: str, data: str | bytes) -> None:
        target = self.path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)

    def commit(self, msg: str) -> None:
        self.env["GIT_AUTHOR_DATE"] = self.env["GIT_COMMITTER_DATE"] = self.clock.next()
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def commit_file(self, rel: str, data: str | bytes, msg: str) -> None:
        self.write(rel, data)
        self.commit(msg)


@dataclass
class Fixture:
    kind: str
    path: Path
    repo: Repo
    base: str = "origin/main"
    head: str = "HEAD"
    diff_files: list[str] | None = None  # expected files in base...head; None = not asserted
    diff_raises: bool = False  # git cannot produce base...head here
    commit_subjects: list[str] | None = None
    extra: dict = field(default_factory=dict)


def _init(root: Path, env: dict, clock: _Clock, name: str = "repo") -> Repo:
    path = root / name
    path.mkdir(parents=True)
    repo = Repo(path, env, clock)
    repo.git("init", "-q")
    repo.git("symbolic-ref", "HEAD", "refs/heads/main")
    return repo


def _seed(repo: Repo, origin: bool = True, files: dict[str, str] | None = None) -> None:
    for rel, data in (files or {"a.py": A_PY}).items():
        repo.write(rel, data)
    repo.commit("chore: init")
    if origin:
        repo.git("update-ref", "refs/remotes/origin/main", "HEAD")
    repo.git("checkout", "-q", "-b", "feature")


def _feature(repo: Repo) -> None:
    repo.commit_file("b.py", B_PY, "feat: add b module")
    repo.commit_file("a.py", A_PY_V2, "fix: tweak helper")


def _basic(root: Path, env: dict, clock: _Clock, name: str = "repo", origin: bool = True) -> Repo:
    repo = _init(root, env, clock, name)
    _seed(repo, origin)
    _feature(repo)
    return repo


def _fx(kind: str, repo: Repo, **kw) -> Fixture:
    return Fixture(kind=kind, path=repo.path, repo=repo, **kw)


def _basic_fx(kind: str, repo: Repo, extra_file: str | None = None, extra_subject: str | None = None) -> Fixture:
    files = sorted([*BASIC_FILES, *([extra_file] if extra_file else [])])
    subjects = [*([extra_subject] if extra_subject else []), *BASIC_SUBJECTS]
    return _fx(kind, repo, diff_files=files, commit_subjects=subjects)


def build(kind: str, root: Path) -> Fixture:
    """Build fixture `kind` under `root` (must exist and be empty). Raises
    FixtureUnavailable when the platform cannot represent it."""
    if kind not in KINDS:
        raise ValueError(f"unknown fixture kind: {kind}")
    home = root / "home"
    home.mkdir()
    env, clock = hermetic_env(home), _Clock()
    work = root / "work"
    work.mkdir()

    if kind == "basic":
        return _basic_fx(kind, _basic(work, env, clock))

    if kind == "no_origin":
        repo = _basic(work, env, clock, origin=False)
        return _fx(kind, repo, diff_raises=True)

    if kind == "detached":
        repo = _basic(work, env, clock)
        repo.git("checkout", "-q", "--detach")
        return _basic_fx(kind, repo)

    if kind in ("shallow", "shallow_multi"):
        src = _basic(work, env, clock, name="src")
        dst = work / "repo"
        flags = ["--depth", "1", "--branch", "feature"]
        if kind == "shallow_multi":
            flags.append("--no-single-branch")
        src.git("clone", "-q", *flags, src.path.as_uri(), str(dst))
        return _fx(kind, Repo(dst, env, clock), diff_raises=True)

    if kind == "crlf":
        repo = _basic(work, env, clock)
        repo.commit_file("crlf.py", b"def f():\r\n    return 1\r\n", "feat: add crlf")
        return _basic_fx(kind, repo, "crlf.py", "feat: add crlf")

    if kind == "binary":
        repo = _basic(work, env, clock)
        repo.commit_file("bin.dat", bytes(range(256)), "feat: add binary")
        return _basic_fx(kind, repo, "bin.dat", "feat: add binary")

    if kind == "symlink":
        if sys.platform == "win32":
            raise FixtureUnavailable("symlinks not reliable on Windows")
        repo = _basic(work, env, clock)
        try:
            os.symlink("a.py", repo.path / "link.py")
        except (OSError, NotImplementedError) as e:
            raise FixtureUnavailable(str(e)) from e
        repo.commit("feat: add symlink")
        return _basic_fx(kind, repo, "link.py", "feat: add symlink")

    if kind == "submodule":
        sub = _init(work, env, clock, name="sub_src")
        sub.commit_file("lib.py", "def lib():\n    return 1\n", "chore: sub init")
        repo = _basic(work, env, clock)
        repo.git("submodule", "add", "-q", sub.path.as_uri(), "vendor")
        repo.commit("feat: add submodule")
        fx = _basic_fx(kind, repo, "vendor", "feat: add submodule")
        fx.diff_files = sorted([".gitmodules", *fx.diff_files])
        return fx

    if kind == "worktree":
        main = _basic(work, env, clock, name="main_repo")
        wt = work / "wt"
        main.git("worktree", "add", "-q", "-b", "feature_wt", str(wt), "feature")
        return _basic_fx(kind, Repo(wt, env, clock))

    if kind == "monorepo":
        repo = _init(work, env, clock)
        _seed(repo, files={
            "packages/svc_a/core.py": SVC_CORE.format(n=1),
            "packages/svc_b/core.py": SVC_CORE.format(n=1),
            "packages/svc_a/api.py": SVC_API,
        })
        repo.commit_file("packages/svc_a/core.py", SVC_CORE.format(n=2), "fix: svc_a util")
        return _fx(kind, repo, diff_files=["packages/svc_a/core.py"], commit_subjects=["fix: svc_a util"])

    if kind == "empty":
        repo = _init(work, env, clock)
        return _fx(kind, repo, diff_raises=True)

    if kind == "nonutf8_path":
        if not sys.platform.startswith("linux"):
            raise FixtureUnavailable("non-UTF-8 filenames only reliable on Linux")
        repo = _basic(work, env, clock)
        raw = os.path.join(os.fsencode(str(repo.path)), b"caf\xe9.py")
        try:
            with open(raw, "wb") as fh:  # noqa: PTH123
                fh.write(b"x = 1\n")
        except OSError as e:
            raise FixtureUnavailable(str(e)) from e
        repo.commit("feat: add non-utf8 path")
        return _fx(kind, repo, commit_subjects=["feat: add non-utf8 path", *BASIC_SUBJECTS])

    if kind == "spaces_path":
        repo = _basic(work, env, clock)
        repo.commit_file("my file.py", "x = 1\n", "feat: add spaced name")
        return _basic_fx(kind, repo, "my file.py", "feat: add spaced name")

    if kind == "latin1_content":
        repo = _basic(work, env, clock)
        repo.commit_file("legacy.py", b"# caf\xe9\nx = 1\n", "feat: add latin1 file")
        return _basic_fx(kind, repo, "legacy.py", "feat: add latin1 file")

    raise AssertionError(kind)  # pragma: no cover
