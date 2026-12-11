"""Single wrapper for external processes (instructions.md section 4).

argv lists only (never a shell), explicit timeout, output cap enforced while
reading, scrubbed environment on request, whole-process-tree cancellation, and
a structured result. No other module may call `subprocess` directly; the
ratchet in tests/harness/test_subprocess_ratchet.py enforces that.

Entry points:
- `run`         capture output (the default for tools and git queries)
- `run_inherit` child shares the terminal (interactive `gh`, `git push`)
- `spawn`       long-lived background child (local model server)
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess  # noqa: S404 - the one sanctioned wrapper
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

STDOUT = subprocess.STDOUT  # for spawn(stderr=proc.STDOUT)
DEFAULT_TIMEOUT_S = 120.0
DEFAULT_MAX_OUTPUT = 20_000_000
_STDERR_TAIL = 2000
_CHUNK = 65536
_WINDOWS_ENV_KEYS = ("SYSTEMROOT", "SYSTEMDRIVE", "PATHEXT", "TEMP", "TMP", "COMSPEC")


@dataclass(frozen=True)
class ProcResult:
    status: str  # "ok" | "nonzero" | "timeout" | "not_found"
    returncode: int | None
    stdout: str
    stderr_tail: str
    stderr: str = ""
    truncated: bool = False
    duration_s: float = 0.0

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def base_env(extra_keys: tuple[str, ...] = ()) -> dict[str, str]:
    """Minimal environment: PATH, the variables a child needs to start on
    Windows, and any `extra_keys` the caller names. Secrets are never copied."""
    keys = ("PATH", *(_WINDOWS_ENV_KEYS if sys.platform == "win32" else ()), *extra_keys)
    return {k: os.environ[k] for k in keys if os.environ.get(k)} | {"PATH": os.environ.get("PATH", "")}


def _group_kwargs(new_group: bool) -> dict:
    if not new_group:
        return {}
    if sys.platform == "win32":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def kill_tree(p: subprocess.Popen) -> None:
    """End `p` and its descendants. POSIX: SIGTERM the group, then SIGKILL after
    a grace period. Windows: `taskkill /T /F`, falling back to killing the child."""
    if sys.platform == "win32":
        try:
            result = subprocess.run(  # noqa: S603
                ["taskkill", "/T", "/F", "/PID", str(p.pid)],  # noqa: S607
                capture_output=True,
                timeout=10,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            result = None
        if result is None or result.returncode != 0 or p.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                p.kill()
        return
    try:
        pgid = os.getpgid(p.pid)
    except ProcessLookupError:
        return
    try:
        os.killpg(pgid, signal.SIGTERM)
        p.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(pgid, signal.SIGKILL)


class _Capture(threading.Thread):
    """Drain one pipe, keeping at most `cap` bytes; keeps draining past the cap
    (so the child never blocks) without storing more."""

    def __init__(self, stream, cap: int) -> None:
        super().__init__(daemon=True)
        self.stream, self.cap = stream, cap
        self.data = bytearray()
        self.truncated = False

    def run(self) -> None:
        try:
            while chunk := self.stream.read(_CHUNK):
                room = self.cap - len(self.data)
                if room > 0:
                    self.data += chunk[:room]
                if len(chunk) > room:
                    self.truncated = True
        except (OSError, ValueError):
            pass


def _decode(data: bytes | bytearray) -> str:
    return bytes(data).decode("utf-8", errors="replace")


def _check_argv(argv: list[str]) -> None:
    if not isinstance(argv, (list, tuple)) or not argv or not all(isinstance(a, str) for a in argv):
        raise TypeError("argv must be a non-empty list[str]")


def run(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: float = DEFAULT_TIMEOUT_S,
    max_output: int = DEFAULT_MAX_OUTPUT,
    env: dict[str, str] | None = None,
    scrub_env: bool = False,
    input_text: str | None = None,
) -> ProcResult:
    """Run `argv`, capturing output. Never raises for process-level failures;
    callers decide what a status means. Output is UTF-8 with replacement, so
    non-UTF-8 bytes cannot crash the caller. On timeout or KeyboardInterrupt the
    whole process tree is killed. `env` replaces the environment; `scrub_env`
    uses `base_env()` when no `env` is given."""
    _check_argv(argv)
    if env is None and scrub_env:
        env = base_env()
    started = time.perf_counter()
    try:
        p = subprocess.Popen(  # noqa: S603
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **_group_kwargs(True),
        )
    except FileNotFoundError:
        return ProcResult("not_found", None, "", f"{argv[0]}: not found", f"{argv[0]}: not found")
    out, err = _Capture(p.stdout, max_output), _Capture(p.stderr, max_output)
    out.start()
    err.start()
    timed_out = False
    try:
        if input_text is not None:
            try:
                p.stdin.write(input_text.encode("utf-8"))
                p.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        try:
            p.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(p)
            p.wait()
    except BaseException:
        kill_tree(p)
        raise
    finally:
        out.join(5)
        err.join(5)
    stderr = _decode(err.data)
    status = "timeout" if timed_out else ("ok" if p.returncode == 0 else "nonzero")
    if timed_out:
        stderr_tail = f"timed out after {timeout}s"
    else:
        stderr_tail = stderr[-_STDERR_TAIL:]
    return ProcResult(
        status,
        None if timed_out else p.returncode,
        _decode(out.data),
        stderr_tail,
        stderr,
        out.truncated or err.truncated,
        time.perf_counter() - started,
    )


def run_inherit(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
) -> ProcResult:
    """Run `argv` sharing this process's stdin/stdout/stderr (interactive
    tools). No capture; the child stays in our process group so Ctrl-C reaches it."""
    _check_argv(argv)
    started = time.perf_counter()
    try:
        done = subprocess.run(argv, cwd=cwd, env=env, timeout=timeout, check=False)  # noqa: S603
    except FileNotFoundError:
        return ProcResult("not_found", None, "", f"{argv[0]}: not found")
    except subprocess.TimeoutExpired:
        return ProcResult("timeout", None, "", f"timed out after {timeout}s", duration_s=time.perf_counter() - started)
    status = "ok" if done.returncode == 0 else "nonzero"
    return ProcResult(status, done.returncode, "", "", duration_s=time.perf_counter() - started)


def spawn(
    argv: list[str],
    *,
    cwd: str | Path | None = None,
    env: dict[str, str] | None = None,
    stdout=None,
    stderr=None,
    new_group: bool = True,
) -> subprocess.Popen:
    """Start a long-lived child (e.g. the local model server) detached into its
    own process group/session. The caller owns its lifecycle (`kill_tree`)."""
    _check_argv(argv)
    return subprocess.Popen(  # noqa: S603
        argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr, **_group_kwargs(new_group)
    )
