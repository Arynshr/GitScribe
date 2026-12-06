"""Harness fixtures. Hermetic git env is applied to the whole test process so
gitscribe's own git calls are isolated from the developer's config too."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from harness.fixtures import FixtureUnavailable, build, hermetic_env

GOLDEN_DIR = Path(__file__).parent / "golden"


def pytest_configure(config: pytest.Config) -> None:
    for m in ("real_git", "real_scanner", "known_defect", "fault_injection"):
        config.addinivalue_line("markers", f"{m}: P1 harness marker")


@pytest.fixture
def make_fixture(tmp_path, monkeypatch):
    for k in [k for k in os.environ if k.startswith("GIT_")]:
        monkeypatch.delenv(k)
    counter = {"n": 0}

    def _make(kind: str):
        counter["n"] += 1
        root = tmp_path / f"fx{counter['n']}_{kind}"
        root.mkdir()
        try:
            fx = build(kind, root)
        except FixtureUnavailable as e:
            pytest.skip(f"fixture {kind} unavailable: {e}")
        for k, v in hermetic_env(root / "home").items():
            if k.startswith("GIT_") or k in ("HOME", "USERPROFILE", "XDG_CONFIG_HOME"):
                monkeypatch.setenv(k, v)
        return fx

    return _make


@pytest.fixture
def golden():
    """Baseline recorder. Files are written ONLY when scripts/harness_report.py
    sets GITSCRIBE_UPDATE_GOLDEN=1; never hand-edit them."""

    def check(name: str, data: object) -> None:
        path = GOLDEN_DIR / f"{name}.json"
        blob = (json.dumps(data, indent=2, sort_keys=True) + "\n").encode("utf-8")
        if os.environ.get("GITSCRIBE_UPDATE_GOLDEN") == "1":
            path.write_bytes(blob)
            return
        if not path.exists():
            pytest.skip(f"no baseline for {name}; run scripts/harness_report.py --update-golden")
        assert path.read_bytes() == blob, f"golden drift: {name}"

    return check
