"""Single wrapper for external processes (instructions.md section 4).

argv lists only (never a shell), explicit timeout, output cap, structured
result. New code must use this instead of calling `subprocess` directly; the
ratchet in tests/harness/test_subprocess_ratchet.py only lets the set of
direct callers shrink.
"""

from __future__ import annotations

import subprocess  # noqa: S404 - the one sanctioned wrapper
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_OUTPUT = 20_000_000


@dataclass(frozen=True)
class ProcResult:
    status: str  # "ok" | "nonzero" | "timeout" | "not_found"
    returncode: int | None
    stdout: str
    stderr_tail: str

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def _decode(data: bytes | None, cap: int) -> str:
    return (data or b"")[:cap].decode("utf-8", errors="replace")


def run(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    max_output: int = DEFAULT_MAX_OUTPUT,
    env: dict[str, str] | None = None,
) -> ProcResult:
    """Run `argv` and never raise for process-level failures; callers decide
    what a status means. Output is decoded as UTF-8 with replacement so
    non-UTF-8 bytes can never crash the caller."""
    if not argv or not all(isinstance(a, str) for a in argv):
        raise TypeError("argv must be a non-empty list[str]")
    try:
        p = subprocess.run(  # noqa: S603
            argv, cwd=cwd, env=env, capture_output=True, timeout=timeout, check=False
        )
    except FileNotFoundError:
        return ProcResult("not_found", None, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired as e:
        return ProcResult("timeout", None, _decode(e.stdout, max_output), f"timed out after {timeout}s")
    status = "ok" if p.returncode == 0 else "nonzero"
    return ProcResult(status, p.returncode, _decode(p.stdout, max_output), _decode(p.stderr, 2000)[-2000:])
