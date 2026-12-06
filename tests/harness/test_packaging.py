"""Packaging drift guard (hardline 12): every package-data pattern must match real
files, and every shipped hook script must be covered. Regression for D2, where
`hooks/pre-push` matched nothing and wheels shipped without hook scripts."""

from __future__ import annotations

import tomllib
from fnmatch import fnmatch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CFG = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
PKG_DATA = CFG["tool"]["setuptools"]["package-data"]


def _pkg_dir(name: str) -> Path:
    return ROOT / "src" / Path(*name.split("."))


def test_every_package_data_pattern_matches_files():
    for pkg, patterns in PKG_DATA.items():
        for pat in patterns:
            assert list(_pkg_dir(pkg).glob(pat)), f"{pkg}: pattern {pat!r} matches nothing"


def test_all_hook_scripts_are_packaged():
    on_disk = {p.name for p in (_pkg_dir("gitscribe") / "hooks").iterdir() if p.is_file()}
    packaged = {n for n in on_disk if any(fnmatch(f"hooks/{n}", pat) for pat in PKG_DATA["gitscribe"])}
    assert packaged == on_disk
