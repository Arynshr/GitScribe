"""Opt-in, local-only operational records. No content or network I/O."""

from __future__ import annotations

import json
import os
import stat
import time
import uuid
from datetime import UTC, datetime

from gitscribe.core import paths

SCHEMA_VERSION = 1
FILENAME = "operations.jsonl"
COMMANDS = frozenset(
    {
        "index",
        "query",
        "generate",
        "create-pr",
        "review",
        "verify",
        "lint",
        "commit",
        "commit-message",
        "merge-preview",
        "profile",
    }
)
OUTCOMES = frozenset({"success", "failed", "skipped", "unavailable", "timeout"})
COUNT_KEYS = frozenset(
    {"files", "symbols", "findings", "calls", "input_tokens", "output_tokens", "bytes"}
)


def record(
    command: str,
    outcome: str,
    duration_s: float,
    counts: dict[str, int] | None = None,
    *,
    enabled: bool = False,
    config: dict | None = None,
) -> bool:
    """Append a fixed-shape record; return False for invalid input or I/O failure.

    This is deliberately called only by explicit, non-hook operations. The
    egress ledger is independent and is never modified here.
    """
    cfg = config or {}
    if not isinstance(cfg, dict):
        return False
    if not (enabled or cfg.get("enabled", False)):
        return False
    counts = counts or {}
    if (
        not isinstance(command, str)
        or command not in COMMANDS
        or not isinstance(outcome, str)
        or outcome not in OUTCOMES
        or not isinstance(duration_s, (int, float))
        or not 0 <= duration_s < float("inf")
        or not isinstance(counts, dict)
        or any(k not in COUNT_KEYS or type(v) is not int or v < 0 for k, v in counts.items())
    ):
        return False
    try:
        max_bytes = int(cfg.get("max_bytes", 3_000_000))
        retention_days = int(cfg.get("retention_days", 30))
        if max_bytes < 1 or retention_days < 1:
            return False
        row = {
            "schema": SCHEMA_VERSION,
            "ts": datetime.now(UTC).isoformat(),
            "run_id": uuid.uuid4().hex,
            "command": command,
            "outcome": outcome,
            "duration_s": round(duration_s, 6),
            "counts": counts,
        }
        data = (json.dumps(row, separators=(",", ":")) + "\n").encode("utf-8")
        if len(data) > max_bytes:
            return False
        path = paths.state_file("logs", FILENAME)
        state = paths.state_dir()
        if state.is_symlink() or path.parent.is_symlink():
            return False
        paths.ensure_private_dir(state)
        paths.ensure_private_dir(path.parent)
        if os.name == "posix" and any(
            stat.S_IMODE(directory.stat().st_mode) != 0o700 for directory in (state, path.parent)
        ):
            return False
        files = [path.with_name(f"{FILENAME}.{n}") for n in (2, 1)] + [path]
        if any(item.is_symlink() for item in files):
            return False
        cutoff = time.time() - retention_days * 86400
        for item in files:
            if item.exists() and item.stat().st_mtime < cutoff:
                item.unlink()
        if path.exists() and path.stat().st_size + len(data) > max_bytes:
            files[0].unlink(missing_ok=True)
            if files[1].exists():
                files[1].replace(files[0])
            path.replace(files[1])
        flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(path, flags, 0o600)
        with os.fdopen(fd, "ab", buffering=0) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return False
            if os.name == "posix":
                os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
        total = sum(item.stat().st_size for item in files if item.exists())
        for item in files[:-1]:
            if item.exists() and total > max_bytes:
                total -= item.stat().st_size
                item.unlink()
        return True
    except (OSError, ValueError, TypeError, OverflowError):
        return False
