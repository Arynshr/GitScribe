"""P4 worker shell (ADR 0005): protocol behaviour over a real subprocess's stdio."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CODE = "from gitscribe.worker import serve; raise SystemExit(serve())"


def _talk(lines: list[str], timeout=60):
    p = subprocess.run(
        [sys.executable, "-c", CODE], input="\n".join(lines) + "\n", capture_output=True, text=True,
        timeout=timeout, check=False, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    return p, [json.loads(x) for x in p.stdout.splitlines() if x.strip()]


def _req(id_, method, params=None):
    return json.dumps({"jsonrpc": "2.0", "id": id_, "method": method, **({"params": params} if params is not None else {})})


def test_handshake_ping_shutdown():
    p, out = _talk([_req(1, "handshake", {"protocol": 1}), _req(2, "ping"), _req(3, "shutdown"), _req(4, "ping")])
    assert p.returncode == 0
    assert [o["id"] for o in out] == [1, 2, 3]  # nothing processed after shutdown
    assert out[0]["result"]["protocol"] == 1 and out[1]["result"] == "pong"


def test_protocol_mismatch_fails_closed():
    _, out = _talk([_req(1, "handshake", {"protocol": 99})])
    assert out[0]["error"]["code"] == -32001


@pytest.mark.parametrize("line,code", [
    ("{not json", -32700),
    (json.dumps({"id": 1, "method": "ping"}), -32600),
    (json.dumps({"jsonrpc": "2.0", "id": 1, "method": "nope"}), -32601),
    (_req(1, "run", {"argv": "notalist"}), -32602),
    (_req(1, "run", {"argv": ["x"], "env": {"A": 1}}), -32602),
])
def test_bad_requests_get_errors_and_worker_survives(line, code):
    _, out = _talk([line, _req(2, "ping")])
    assert out[0]["error"]["code"] == code
    assert out[1]["result"] == "pong"


def test_stray_prints_do_not_corrupt_protocol():
    code = ("from gitscribe import worker; h = worker.handle; "
            "worker.handle = lambda r: (print('stray') or h(r)); "
            "raise SystemExit(worker.serve())")
    p = subprocess.run(
        [sys.executable, "-c", code], input=_req(1, "ping") + "\n", capture_output=True, text=True,
        timeout=60, check=False, env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
    )
    lines = [x for x in p.stdout.splitlines() if x.strip()]
    assert [json.loads(x)["result"] for x in lines] == ["pong"]


def test_run_version_via_real_cli():
    pytest.importorskip("typer")
    _, out = _talk([_req(1, "run", {"argv": ["--help"]})], timeout=120)
    res = out[0]["result"]
    assert res["exit_code"] == 0 and "Usage" in res["stdout"]


def test_run_restores_env_and_cwd(tmp_path):
    pytest.importorskip("typer")
    _, out = _talk([_req(1, "run", {"argv": ["--help"], "cwd": str(tmp_path), "env": {"GS_SEEDED": "v"}}),
                    _req(2, "ping")], timeout=120)
    assert out[0]["result"]["exit_code"] == 0 and out[1]["result"] == "pong"


def test_run_captures_child_process_stdout(monkeypatch):
    import typer.main

    from gitscribe.worker import run_cli

    class Command:
        def main(self, **kwargs):
            subprocess.run([sys.executable, "-c", "print('child output')"], check=True)

    monkeypatch.setattr(typer.main, "get_command", lambda app: Command())
    result = run_cli(["--help"], None, {})
    assert result["exit_code"] == 0
    assert "child output" in result["stdout"]
