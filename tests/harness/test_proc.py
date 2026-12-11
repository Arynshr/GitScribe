"""core.proc: the one wrapper for external processes."""

from __future__ import annotations

import os
import sys
import time

import pytest

from gitscribe.core import proc

PY = sys.executable


def test_capture_and_statuses():
    ok = proc.run([PY, "-c", "import sys;print('out');sys.stderr.write('err')"])
    assert ok.ok and ok.stdout.strip() == "out" and ok.stderr == "err" and ok.stderr_tail == "err"
    bad = proc.run([PY, "-c", "import sys;sys.exit(3)"])
    assert bad.status == "nonzero" and bad.returncode == 3
    assert proc.run(["definitely-not-a-binary-xyz"]).status == "not_found"


def test_argv_must_be_a_list_of_strings():
    for bad in ("ls -l", [], [1], None):
        with pytest.raises(TypeError):
            proc.run(bad)  # type: ignore[arg-type]


def test_timeout_kills_the_whole_tree(tmp_path):
    pid_file = tmp_path / "pid"
    code = (
        "import subprocess,sys,time;"
        "g=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        f"open(r'{pid_file}','w').write(str(g.pid));time.sleep(60)"
    )
    started = time.time()
    result = proc.run([PY, "-c", code], timeout=1.5)
    assert result.status == "timeout" and result.returncode is None and time.time() - started < 15
    grandchild = int(pid_file.read_text())
    deadline = time.time() + 5
    while time.time() < deadline and _alive(grandchild):
        time.sleep(0.1)
    assert not _alive(grandchild)


def _alive(pid: int) -> bool:
    if sys.platform == "win32":
        import subprocess  # noqa: S404 - test-only liveness probe

        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True)  # noqa: S603,S607
        return str(pid) in out.stdout
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # a killed child awaiting reaping is a zombie, not alive
        with open(f"/proc/{pid}/status") as f:
            return "State:\tZ" not in f.read()
    except OSError:
        return True


def test_output_cap_is_enforced_while_reading():
    result = proc.run([PY, "-c", "import sys;sys.stdout.write('x'*5_000_000)"], max_output=1000)
    assert result.status == "ok" and result.truncated and len(result.stdout) == 1000


def test_non_utf8_output_does_not_crash():
    assert proc.run([PY, "-c", "import sys;sys.stdout.buffer.write(b'\\xff\\xfeok')"]).stdout.endswith("ok")


def test_scrubbed_environment_drops_secrets(monkeypatch):
    monkeypatch.setenv("API_KEY", "super-secret")
    out = proc.run([PY, "-c", "import os;print(sorted(os.environ))"], scrub_env=True).stdout
    assert "API_KEY" not in out


def test_stdin_is_passed():
    assert proc.run([PY, "-c", "import sys;print(sys.stdin.read().upper())"], input_text="abc").stdout.strip() == "ABC"


def test_run_inherit_and_spawn():
    assert proc.run_inherit([PY, "-c", "import sys;sys.exit(2)"]).returncode == 2
    assert proc.run_inherit(["nope-xyz"]).status == "not_found"
    child = proc.spawn([PY, "-c", "import time;time.sleep(60)"])
    proc.kill_tree(child)
    child.wait(timeout=10)
    assert child.returncode is not None
