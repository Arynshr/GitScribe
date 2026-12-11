"""Per-repo local state location (security.md R13/section 10, ADR 0008).

State (index, PR memory, LLM log, egress ledger) lives in the user's data
directory, keyed by the repo root, never inside the analyzed repository.
Pure stdlib; no work happens at import time beyond defining names.

Resolution order for the state directory:
1. `GITSCRIBE_STATE_DIR` - explicit override, used as-is.
2. `<user data dir>/gitscribe/repos/<repo-name>-<hash of repo root>`.

The repo root is the nearest ancestor of the working directory containing
`.git` (directory or file, so worktrees/submodules work); if there is none,
the working directory itself.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
from pathlib import Path

STATE_ENV = "GITSCRIBE_STATE_DIR"
LEGACY_DIRNAME = "Storage"


def user_data_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = str(Path.home() / "Library" / "Application Support")
    else:
        base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "gitscribe"


def repo_root(start: str | os.PathLike | None = None) -> Path:
    current = Path(start or Path.cwd()).resolve()
    for directory in (current, *current.parents):
        if (directory / ".git").exists():
            return directory
    return current


def repo_key(root: Path) -> str:
    return hashlib.sha256(str(root.resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def state_dir(start: str | os.PathLike | None = None) -> Path:
    override = os.environ.get(STATE_ENV)
    if override:
        return Path(override).expanduser().resolve()
    root = repo_root(start)
    name = re.sub(r"[^A-Za-z0-9._-]", "_", root.name)[:40] or "repo"
    return user_data_dir() / "repos" / f"{name}-{repo_key(root)}"


def state_file(*parts: str, start: str | os.PathLike | None = None) -> Path:
    """Path of a state file. Does not create anything."""
    return state_dir(start).joinpath(*parts)


def legacy_file(*parts: str, start: str | os.PathLike | None = None) -> Path:
    """Where pre-ADR-0008 versions kept state: `<cwd>/Storage/...`."""
    return Path(start or Path.cwd()).joinpath(LEGACY_DIRNAME, *parts)


def ensure_private_dir(path: Path) -> Path:
    """Create `path` (and parents) owner-only on POSIX. Windows relies on the
    per-user data dir's inherited ACLs."""
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "posix":
        try:
            path.chmod(0o700)
        except OSError:
            pass
    return path


def secure_file(path: Path) -> None:
    if os.name == "posix" and path.exists():
        try:
            path.chmod(0o600)
        except OSError:
            pass


def migrate_legacy(name: str, dest: Path, start: str | os.PathLike | None = None) -> bool:
    """Copy (never move) a legacy `Storage/<name>` file to `dest` once.

    Only for data that cannot be rebuilt (PR memory). The derived index is
    simply rebuilt. Returns True if a copy was made.
    """
    src = legacy_file(name, start=start)
    if dest.exists() or not src.is_file():
        return False
    ensure_private_dir(dest.parent)
    shutil.copy2(src, dest)
    secure_file(dest)
    return True
