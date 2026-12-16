"""`gitscribe purge`: remove everything GitScribe derived from or recorded about a repository
(security.md section 10): index, call graph, embeddings, PR memory, logs, scratch worktrees and the
egress ledger. Nothing is ever deleted in the repository itself.

Safety rules, all enforced here rather than by the caller:
* only paths inside the per-user GitScribe directories are touched; a path that resolves elsewhere
  (symlink, `..`) is refused, and a symlink is removed as a link, never followed;
* when `GITSCRIBE_STATE_DIR` points at a directory the user chose, only GitScribe's own file names
  inside it are removed, never the directory's other content;
* `plan()` removes nothing; `execute()` reports exactly what it removed and what it could not.

Stdlib only.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from gitscribe.core import egress_gateway, paths

# Names GitScribe writes inside a state directory (index_store, memory, telemetry, egress ledger,
# merge preview). Used verbatim when the state dir is a user-chosen override.
STATE_FILES = tuple(
    f"{base}{suffix}"
    for base in ("gitscribe_index.db", "gitscribe.db")
    for suffix in ("", "-wal", "-shm", "-journal")
) + (egress_gateway.LEDGER_NAME, egress_gateway.LEDGER_NAME + ".1")
STATE_DIRS = ("logs", "worktrees")
LEGACY_DIRNAME = paths.LEGACY_DIRNAME


class PurgeRefused(RuntimeError):
    """A target resolved outside GitScribe's own directories."""


@dataclass
class PurgePlan:
    scope: str
    targets: list[Path] = field(default_factory=list)  # files or directories to remove
    keep_dir: bool = False  # a user-chosen state dir: delete our files, keep the directory
    state: Path | None = None  # the repo state dir this plan was made for
    notes: list[str] = field(default_factory=list)

    def size(self) -> int:
        return sum(_size(t) for t in self.targets)


@dataclass
class PurgeResult:
    removed: list[str] = field(default_factory=list)
    failed: list[tuple[str, str]] = field(default_factory=list)
    bytes_freed: int = 0

    @property
    def ok(self) -> bool:
        return not self.failed


def _size(path: Path) -> int:
    try:
        if path.is_symlink() or path.is_file():
            return path.lstat().st_size
        return sum(f.lstat().st_size for f in path.rglob("*") if f.is_file() and not f.is_symlink())
    except OSError:
        return 0


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _cache_root() -> Path:
    return Path(os.environ.get("GITSCRIBE_HOME", Path.home() / ".cache" / "gitscribe"))


def plan(
    scope: str = "repo",
    *,
    include_tools: bool = False,
    include_models: bool = False,
    start: str | os.PathLike | None = None,
) -> PurgePlan:
    """What `execute` would remove. `scope`: "repo" (the repository containing `start`) or "all"."""
    if scope not in ("repo", "all"):
        raise ValueError("scope must be 'repo' or 'all'")
    result = PurgePlan(scope=scope)
    repos_root = paths.user_data_dir() / "repos"

    override = os.environ.get(paths.STATE_ENV)
    if scope == "repo":
        state = paths.state_dir(start)
        result.state = state
        if override:
            result.keep_dir = True
            result.targets += [state / n for n in (*STATE_FILES, *STATE_DIRS) if (state / n).exists() or (state / n).is_symlink()]
        elif state.exists() or state.is_symlink():
            result.targets.append(state)
    else:
        if repos_root.is_dir():
            result.targets += sorted(p for p in repos_root.iterdir())
        if override:
            state = Path(override).expanduser()
            result.keep_dir = False
            result.targets += [state / n for n in (*STATE_FILES, *STATE_DIRS) if (state / n).exists()]
            result.notes.append(f"also cleaned GitScribe's files in the GITSCRIBE_STATE_DIR override: {state}")

    if include_tools:
        for p in (paths.user_data_dir() / "tools", paths.user_data_dir() / "tools.lock.json"):
            if p.exists():
                result.targets.append(p)
    if include_models:
        for name in ("models", "llama-server"):
            p = _cache_root() / name
            if p.exists():
                result.targets.append(p)

    legacy = paths.legacy_file(start=start)
    if legacy.is_dir():
        result.notes.append(
            f"{legacy} (the old in-repo Storage/ folder) is inside your repository and was NOT touched; "
            "delete it yourself if you no longer need it"
        )
    return result


def _allowed_roots(include_models: bool) -> list[Path]:
    roots = [paths.user_data_dir()]
    override = os.environ.get(paths.STATE_ENV)
    if override:
        roots.append(Path(override).expanduser())
    if include_models:
        roots.append(_cache_root())
    return roots


def execute(p: PurgePlan, *, include_models: bool = False) -> PurgeResult:
    result = PurgeResult()
    roots = _allowed_roots(include_models)
    for target in p.targets:
        if target.is_symlink():
            # remove the link itself; never follow it
            if not any(_inside(target.parent, r) for r in roots):
                raise PurgeRefused(f"{target} is outside GitScribe's directories")
            try:
                target.unlink()
                result.removed.append(str(target))
            except OSError as exc:
                result.failed.append((str(target), str(exc)))
            continue
        if not any(_inside(target, r) for r in roots):
            raise PurgeRefused(f"{target} resolves outside GitScribe's directories; refusing to delete it")
        size = _size(target)
        try:
            if target.is_dir():
                shutil.rmtree(target)
            else:
                target.unlink()
        except FileNotFoundError:
            continue
        except OSError as exc:
            result.failed.append((str(target), str(exc)))
            continue
        result.removed.append(str(target))
        result.bytes_freed += size
    if p.keep_dir and p.state is not None:
        try:
            p.state.rmdir()  # only succeeds when nothing else is in the user's directory
        except OSError:
            pass
    return result
