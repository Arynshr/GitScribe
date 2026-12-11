"""Test isolation: per-repo state and user-level config never touch the
developer's real directories (ADR 0006/0008)."""

from __future__ import annotations

import os
import tempfile

# Must run before any gitscribe import: memory/telemetry/index_store compute
# their default paths at import time from this variable.
_ROOT = tempfile.mkdtemp(prefix="gitscribe-tests-")
os.environ.setdefault("GITSCRIBE_STATE_DIR", os.path.join(_ROOT, "state"))

import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _isolated_user_dirs(monkeypatch, tmp_path):
    user_cfg = tmp_path / "user-config"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(user_cfg))
    monkeypatch.setenv("APPDATA", str(user_cfg))
    for var in ("GITSCRIBE_OFFLINE", "GITSCRIBE_TRUST_REPO_CONFIG", "GITSCRIBE_ALLOW_DOWNLOADS"):
        monkeypatch.delenv(var, raising=False)
