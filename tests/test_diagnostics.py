"""Local operational records are bounded, private, and never affect commands."""

import json
import os
import socket
import time

import pytest

from gitscribe.core import paths


@pytest.fixture(autouse=True)
def state(tmp_path, monkeypatch):
    monkeypatch.setenv("GITSCRIBE_STATE_DIR", str(tmp_path / "state"))


def test_config_controls_local_diagnostics():
    from gitscribe.core.config_schema import DiagnosticsConfig

    assert DiagnosticsConfig().enabled is False
    assert DiagnosticsConfig().retention_days == 30
    assert DiagnosticsConfig().max_bytes == 3_000_000
    with pytest.raises(ValueError):
        DiagnosticsConfig(max_bytes=0)


def test_record_is_versioned_private_and_has_no_payload(tmp_path, monkeypatch):
    from gitscribe.core import diagnostics

    seeded_value = "sk-seeded-secret-value"
    monkeypatch.setenv("API_KEY", seeded_value)
    monkeypatch.setenv("GITSCRIBE_OFFLINE", "1")
    attempted = []
    monkeypatch.setattr(socket, "create_connection", lambda *a, **kw: attempted.append(a))
    assert diagnostics.record("query", "success", 0.25, {"files": 2}, enabled=True)
    path = paths.state_file("logs", "operations.jsonl")
    row = json.loads(path.read_text().strip())
    assert row == {
        "schema": 1,
        "command": "query",
        "outcome": "success",
        "duration_s": 0.25,
        "counts": {"files": 2},
        "ts": row["ts"],
        "run_id": row["run_id"],
    }
    assert seeded_value not in path.read_text()
    assert attempted == []
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        assert paths.state_dir().stat().st_mode & 0o777 == 0o700


def test_record_rejects_untrusted_fields_and_fails_open(monkeypatch):
    from gitscribe.core import diagnostics

    assert not diagnostics.record("query", "success", 0.1, {"/secret/path": 1}, enabled=True)
    monkeypatch.setattr(
        paths, "ensure_private_dir", lambda path: (_ for _ in ()).throw(OSError("denied"))
    )
    assert not diagnostics.record("query", "success", 0.1, {"files": 1}, enabled=True)


def test_invalid_record_types_fail_open():
    from gitscribe.core import diagnostics

    assert not diagnostics.record([], "success", 0.1, enabled=True)
    assert not diagnostics.record("query", "success", "slow", enabled=True)


def test_record_rotates_and_expires(tmp_path, monkeypatch):
    from gitscribe.core import diagnostics

    cfg = {"enabled": True, "max_bytes": 260, "retention_days": 30}
    for _ in range(8):
        diagnostics.record("query", "success", 0.1, {"files": 1}, config=cfg)
    base = paths.state_file("logs", "operations.jsonl")
    assert base.exists()
    assert sum(p.stat().st_size for p in base.parent.glob("operations.jsonl*")) <= 260
    assert len(list(base.parent.glob("operations.jsonl*"))) <= 3
    old = base.with_name("operations.jsonl.2")
    old.write_text("expired\n")
    expired_at = time.time() - 31 * 86400
    os.utime(old, (expired_at, expired_at))
    diagnostics.record("query", "success", 0.1, config=cfg)
    assert not old.exists() or old.read_text() != "expired\n"


def test_total_cap_includes_every_rotated_file(tmp_path):
    from gitscribe.core import diagnostics

    cfg = {"enabled": True, "max_bytes": 420, "retention_days": 30}
    for _ in range(6):
        diagnostics.record("query", "success", 0.1, config=cfg)
    base = paths.state_file("logs", "operations.jsonl")
    assert sum(p.stat().st_size for p in base.parent.glob("operations.jsonl*")) <= 420


def test_symlinked_log_cannot_redirect_diagnostic_write(tmp_path):
    from gitscribe.core import diagnostics

    logs = paths.state_file("logs")
    logs.mkdir(parents=True)
    target = tmp_path / "protected"
    target.write_text("keep")
    (logs / "operations.jsonl").symlink_to(target)
    assert not diagnostics.record("query", "success", 0.1, enabled=True)
    assert target.read_text() == "keep"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")
def test_record_refuses_nonprivate_directory(monkeypatch):
    from gitscribe.core import diagnostics

    def public_directory(path):
        path.mkdir(parents=True, exist_ok=True)
        path.chmod(0o755)
        return path

    monkeypatch.setattr(paths, "ensure_private_dir", public_directory)
    assert not diagnostics.record("query", "success", 0.1, enabled=True)


def test_purge_removes_diagnostic_records(tmp_path):
    from gitscribe.core import diagnostics, purge

    assert diagnostics.record("query", "success", 0.1, enabled=True)
    path = paths.state_file("logs", "operations.jsonl")
    assert path.exists()
    assert purge.execute(purge.plan("repo")).ok
    assert not path.exists()


def test_opted_in_index_command_writes_one_local_record(tmp_path, monkeypatch):
    from typer.testing import CliRunner

    from gitscribe.cli import app
    from gitscribe.core.indexer import index_store

    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / ".git").mkdir()
    (repo / "a.py").write_text("def answer():\n    return 42\n")
    config = tmp_path / "user.yaml"
    config.write_text(
        "llm:\n  model: example\n  fallback_model: example\ndiagnostics:\n  enabled: true\n"
    )
    monkeypatch.setenv("GITSCRIBE_CONFIG", str(config))
    monkeypatch.chdir(repo)
    monkeypatch.setattr(index_store, "embed_symbols", lambda symbols, cfg: [])
    result = CliRunner().invoke(app, ["index", "--json"])
    assert result.exit_code == 0, result.output
    path = paths.state_file("logs", "operations.jsonl")
    row = json.loads(path.read_text().strip())
    assert row["command"] == "index" and row["outcome"] == "success"
    assert row["counts"]["files"] == 1 and row["counts"]["symbols"] >= 1
