"""Tool manager: pinned + SHA-256-verified binaries, offline install, modes (ADR 0011)."""

from __future__ import annotations

import hashlib
import io
import os
import tarfile
import zipfile
from pathlib import Path

import pytest

from gitscribe.core import egress_gateway, paths, tools
from gitscribe.validation.analysis.models import ScannerCommand
from gitscribe.validation.analysis.runner import ScannerExecutionError, run_scanner_command

BINARY = b"#!/bin/sh\necho osv-scanner 9.9.9\n"


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "user_data_dir", lambda: tmp_path / "data")
    monkeypatch.delenv(tools.MODE_ENV, raising=False)
    monkeypatch.delenv(egress_gateway.OFFLINE_ENV, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GITSCRIBE_CONFIG", "")
    return tmp_path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _tar(tmp_path, member="pkg/osv-scanner", data=BINARY) -> tuple[Path, str]:
    path = tmp_path / "a.tar.gz"
    with tarfile.open(path, "w:gz") as tf:
        info = tarfile.TarInfo(member)
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    return path, _sha(path.read_bytes())


def _pin(sha, archive="tar.gz", member="pkg/osv-scanner", version="9.9.9"):
    tools.pin("osv-scanner", version=version, url="https://example.invalid/x", sha256=sha,
              archive=archive, member=member)


def test_pin_validates_inputs():
    with pytest.raises(tools.ToolError, match="https"):
        tools.pin("osv-scanner", version="1", url="http://x", sha256="0" * 64)
    with pytest.raises(tools.ToolError, match="64"):
        tools.pin("osv-scanner", version="1", url="https://x", sha256="abc")
    with pytest.raises(tools.ToolError, match="member"):
        tools.pin("osv-scanner", version="1", url="https://x", sha256="0" * 64, archive="zip")
    with pytest.raises(tools.ToolError, match="\\.\\."):
        tools.pin("osv-scanner", version="1", url="https://x", sha256="0" * 64, archive="zip", member="../x")
    with pytest.raises(tools.ToolError, match="Python package"):
        tools.pin("semgrep", version="1", url="https://x", sha256="0" * 64)
    with pytest.raises(tools.ToolError, match="unknown tool"):
        tools.pin("nope", version="1", url="https://x", sha256="0" * 64)


def test_install_from_file_verifies_then_resolves_as_managed(isolated):
    archive, sha = _tar(isolated)
    _pin(sha)
    path = tools.install_from_file("osv-scanner", archive)
    r = tools.resolve("osv-scanner")
    assert r.source == "managed" and r.usable and r.path == str(path) and r.version == "9.9.9"
    assert tools.command_name("osv-scanner") == str(path)
    if os.name == "posix":
        assert path.stat().st_mode & 0o111


def test_wrong_hash_installs_nothing(isolated):
    archive, _ = _tar(isolated)
    _pin("0" * 64)
    with pytest.raises(tools.ToolError, match="does not match"):
        tools.install_from_file("osv-scanner", archive)
    assert not tools.managed_dir("osv-scanner", "9.9.9").exists()


def test_unpinned_or_hashless_pin_refuses_to_install(isolated):
    archive, _ = _tar(isolated)
    with pytest.raises(tools.ToolError, match="nothing is pinned"):
        tools.install_from_file("osv-scanner", archive)


def test_modified_managed_binary_is_tampered_and_never_falls_back(isolated, monkeypatch):
    archive, sha = _tar(isolated)
    _pin(sha)
    path = tools.install_from_file("osv-scanner", archive)
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: f"/usr/bin/{n}")
    path.write_bytes(BINARY + b"# evil\n")
    r = tools.resolve("osv-scanner")
    assert r.status == "tampered" and not r.usable and "SHA-256" in r.reason
    assert tools.command_name("osv-scanner") == "osv-scanner"  # bare name, not a managed path
    assert tools.preflight_reason("osv-scanner")  # did-not-run, even though PATH has one


def test_deep_verify_catches_same_size_same_mtime_edit(isolated):
    archive, sha = _tar(isolated)
    _pin(sha)
    path = tools.install_from_file("osv-scanner", archive)
    st = path.stat()
    path.write_bytes(bytes(reversed(BINARY)))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert tools.resolve("osv-scanner").usable  # cheap path trusts the unchanged stat
    assert tools.resolve("osv-scanner", deep=True).status == "tampered"


def test_changing_the_pin_invalidates_the_install(isolated):
    archive, sha = _tar(isolated)
    _pin(sha)
    tools.install_from_file("osv-scanner", archive)
    _pin("1" * 64)  # same version, different artifact hash
    assert tools.resolve("osv-scanner").status == "tampered"


def test_modes(isolated, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: f"/usr/bin/{n}")
    archive, sha = _tar(isolated)
    _pin(sha)
    assert tools.resolve("osv-scanner").source == "system"  # auto, nothing installed
    tools.install_from_file("osv-scanner", archive)
    assert tools.resolve("osv-scanner").source == "managed"  # auto prefers managed
    monkeypatch.setenv(tools.MODE_ENV, "system")
    assert tools.resolve("osv-scanner").source == "system"
    monkeypatch.setenv(tools.MODE_ENV, "managed")
    tools.remove("osv-scanner")
    r = tools.resolve("osv-scanner")
    assert not r.usable and r.status == "not-installed" and "tools install" in r.reason


def test_missing_message_matches_the_legacy_text(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda *a, **k: None)
    assert tools.preflight_reason("ruff") == "ruff not found on PATH"
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: f"/bin/{n}")
    assert tools.preflight_reason("ruff") is None and tools.command_name("ruff") == "ruff"


def test_minimum_version_is_enforced_on_system_binaries(isolated, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: "/bin/osv-scanner")
    monkeypatch.setattr(tools, "detect_version", lambda p: "1.2.3")
    tools.pin("osv-scanner", version="2.0.0", url="https://x", sha256="0" * 64, min_version="2.0.0")
    r = tools.resolve("osv-scanner")
    assert r.status == "below-minimum" and not r.usable and "older" in r.reason


def test_unparseable_system_version_cannot_satisfy_minimum(isolated, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda n, *a, **k: "/bin/osv-scanner")
    monkeypatch.setattr(tools, "detect_version", lambda p: "dev")
    tools.pin("osv-scanner", version="2.0.0", url="https://x", sha256="0" * 64, min_version="2.0.0")
    r = tools.resolve("osv-scanner")
    assert r.status == "below-minimum" and not r.usable


def test_detect_version_reports_explicit_dev_build(monkeypatch):
    from gitscribe.core.proc import ProcResult

    monkeypatch.setattr(tools.proc, "run", lambda *a, **k: ProcResult("ok", 0, "betterleaks version dev", ""))
    assert tools.detect_version("/bin/betterleaks") == "dev"


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable fixture")
def test_semgrep_version_probe_disables_network_check(tmp_path):
    binary = tmp_path / "semgrep"
    binary.write_text(
        "#!/bin/sh\n"
        "if [ \"$1\" = --version ] && [ \"$2\" = --disable-version-check ]; then\n"
        "  echo 1.2.3\n"
        "else\n"
        "  exit 2\n"
        "fi\n"
    )
    binary.chmod(0o755)
    assert tools.detect_version(str(binary)) == "1.2.3"


def test_zip_and_plain_artifacts(isolated):
    zpath = isolated / "a.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("bin/osv-scanner", BINARY)
    _pin(_sha(zpath.read_bytes()), archive="zip", member="bin/osv-scanner")
    assert tools.install_from_file("osv-scanner", zpath).is_file()
    plain = isolated / "raw"
    plain.write_bytes(BINARY)
    _pin(_sha(BINARY), archive="none", member=None, version="9.9.8")
    assert tools.install_from_file("osv-scanner", plain).is_file()


def test_missing_or_non_regular_archive_member_is_refused(isolated):
    archive, sha = _tar(isolated, member="pkg/other")
    _pin(sha)
    with pytest.raises(tools.ToolError, match="no member"):
        tools.install_from_file("osv-scanner", archive)
    assert not tools.managed_dir("osv-scanner", "9.9.9").exists()  # nothing half-installed


def test_download_goes_through_the_gateway_and_offline_points_to_from_file(isolated, monkeypatch):
    archive, sha = _tar(isolated)
    _pin(sha)
    seen = {}

    def fake_fetch(url, dest, **kw):
        seen.update(url=url, sha=kw["expected_sha256"])
        dest.write_bytes(archive.read_bytes())
        return sha

    monkeypatch.setattr(egress_gateway, "fetch_to_file", fake_fetch)
    tools.install("osv-scanner")
    assert seen == {"url": "https://example.invalid/x", "sha": sha}
    assert tools.resolve("osv-scanner").source == "managed"

    tools.remove("osv-scanner")

    def denied(*a, **k):
        raise egress_gateway.EgressDenied("offline mode: not downloading osv-scanner 9.9.9")

    monkeypatch.setattr(egress_gateway, "fetch_to_file", denied)
    with pytest.raises(tools.ToolError, match="--from-file"):
        tools.install("osv-scanner")


def test_scanner_needing_network_does_not_run_when_offline(monkeypatch):
    monkeypatch.setenv(egress_gateway.OFFLINE_ENV, "1")
    with pytest.raises(ScannerExecutionError, match="offline"):
        run_scanner_command(ScannerCommand(args=["osv-scanner", "scan"], network_required=True))


def test_scanner_without_network_need_is_unaffected_by_offline(monkeypatch):
    import sys

    monkeypatch.setenv(egress_gateway.OFFLINE_ENV, "1")
    res = run_scanner_command(ScannerCommand(args=[sys.executable, "-c", "print(1)"]))
    assert res.returncode == 0
