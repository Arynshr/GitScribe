"""Python worker shell for the Go front door (phase.md P4, ADR 0005; experimental).

Newline-delimited JSON-RPC 2.0 over stdio. The existing package runs unchanged
behind it: `run` executes the normal Typer CLI in-process with captured output.

Methods: handshake {protocol} | ping | run {argv, cwd?, env?} | shutdown.
Rules: stdout is the protocol channel only (stray prints are sent to stderr);
credentials arrive per request in `env`, are applied for that job and restored
after; nothing from `env`/argv/output is ever logged here.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import platform
import sys
import tempfile
from typing import Any, TextIO

PROTOCOL_VERSION = 1
MAX_LINE = 16 * 1024 * 1024
MAX_CAPTURE = 8 * 1024 * 1024

PARSE_ERROR, INVALID_REQUEST, METHOD_NOT_FOUND, INVALID_PARAMS = -32700, -32600, -32601, -32602
PROTOCOL_MISMATCH = -32001


def _version() -> str:
    try:
        from importlib.metadata import version

        return version("gitscribe")
    except Exception:
        return "unknown"


def _ok(rid: Any, result: Any) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "result": result}


def _err(rid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": message}}


def _cap(text: str) -> tuple[str, bool]:
    return (text[:MAX_CAPTURE], True) if len(text) > MAX_CAPTURE else (text, False)


def run_cli(argv: list[str], cwd: str | None, env: dict[str, str]) -> dict:
    """Execute the CLI in-process. Returns {exit_code, stdout, stderr, truncated}."""
    import click
    import typer

    from gitscribe.validation.cli import app

    out, err = io.StringIO(), io.StringIO()
    saved_env = {k: os.environ.get(k) for k in env}
    old_cwd = os.getcwd()
    code = 0
    try:
        if cwd:
            os.chdir(cwd)
        os.environ.update(env)
        # Subprocesses inherit OS file descriptors, not redirect_stdout's Python
        # stream. Capture both so a child cannot write into the JSON-RPC channel.
        with tempfile.TemporaryFile() as child_out, tempfile.TemporaryFile() as child_err:
            saved_stdout, saved_stderr = os.dup(1), os.dup(2)
            try:
                os.dup2(child_out.fileno(), 1)
                os.dup2(child_err.fileno(), 2)
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    try:
                        typer.main.get_command(app).main(args=argv, prog_name="gitscribe", standalone_mode=False)
                    except click.exceptions.Exit as e:
                        code = e.exit_code
                    except click.exceptions.Abort:
                        code = 1
                    except click.exceptions.ClickException as e:
                        e.show(file=err)
                        code = e.exit_code
                    except SystemExit as e:
                        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
                    except Exception as e:
                        err.write(f"internal error: {type(e).__name__}\n")
            finally:
                os.dup2(saved_stdout, 1)
                os.dup2(saved_stderr, 2)
                os.close(saved_stdout)
                os.close(saved_stderr)
            child_out.seek(0)
            child_err.seek(0)
            out.write(child_out.read(MAX_CAPTURE + 1).decode("utf-8", errors="replace"))
            err.write(child_err.read(MAX_CAPTURE + 1).decode("utf-8", errors="replace"))
    finally:
        os.chdir(old_cwd)
        for k, v in saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    so, t1 = _cap(out.getvalue())
    se, t2 = _cap(err.getvalue())
    return {"exit_code": code, "stdout": so, "stderr": se, "truncated": t1 or t2}


def _valid_run_params(p: Any) -> str | None:
    if not isinstance(p, dict):
        return "params must be an object"
    argv = p.get("argv")
    if not isinstance(argv, list) or not all(isinstance(a, str) for a in argv):
        return "argv must be a list of strings"
    if p.get("cwd") is not None and not isinstance(p["cwd"], str):
        return "cwd must be a string"
    env = p.get("env")
    if env is not None and not (isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())):
        return "env must be a string map"
    return None


def handle(req: Any) -> tuple[dict, bool]:
    """Returns (response, should_stop)."""
    if not isinstance(req, dict) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
        return _err(req.get("id") if isinstance(req, dict) else None, INVALID_REQUEST, "invalid request"), False
    rid, method, params = req.get("id"), req["method"], req.get("params")
    if method == "handshake":
        want = params.get("protocol") if isinstance(params, dict) else None
        if want != PROTOCOL_VERSION:
            return _err(rid, PROTOCOL_MISMATCH, f"protocol mismatch: worker speaks {PROTOCOL_VERSION}"), False
        return _ok(rid, {"protocol": PROTOCOL_VERSION, "gitscribe": _version(),
                         "python": platform.python_version(), "pid": os.getpid()}), False
    if method == "ping":
        return _ok(rid, "pong"), False
    if method == "shutdown":
        return _ok(rid, "bye"), True
    if method == "run":
        problem = _valid_run_params(params)
        if problem:
            return _err(rid, INVALID_PARAMS, problem), False
        return _ok(rid, run_cli(params["argv"], params.get("cwd"), params.get("env") or {})), False
    return _err(rid, METHOD_NOT_FOUND, f"unknown method: {method}"), False


def serve(stdin: TextIO | None = None, stdout: TextIO | None = None) -> int:
    real = stdout is None
    inp = stdin or sys.stdin
    out = stdout or sys.stdout
    if real:
        sys.stdout = sys.stderr  # stray prints must not corrupt the protocol channel
    for line in inp:
        line = line.strip()
        if not line:
            continue
        if len(line) > MAX_LINE:
            resp, stop = _err(None, INVALID_REQUEST, "request too large"), False
        else:
            try:
                resp, stop = handle(json.loads(line))
            except json.JSONDecodeError:
                resp, stop = _err(None, PARSE_ERROR, "parse error"), False
        out.write(json.dumps(resp, separators=(",", ":")) + "\n")
        out.flush()
        if stop:
            return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(serve())
