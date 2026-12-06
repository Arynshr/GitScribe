"""instructions.md section 4: external processes go through core.proc.
Ratchet: the set of modules calling `subprocess` directly may only shrink.
When you migrate a module to core.proc, remove it from LEGACY_DIRECT_CALLERS."""

from __future__ import annotations

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src" / "gitscribe"
LEGACY_DIRECT_CALLERS = {
    "cli.py", "core/analysis/linter.py", "core/hooks.py", "core/merge_preview/worktree.py",
    "validation/analysis/runner.py", "validation/cli.py", "validation/config.py", "validation/sandbox.py",
}
SANCTIONED = {"core/proc.py"}


def _importers() -> set[str]:
    found = set()
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for n in ast.walk(tree):
            if (isinstance(n, ast.Import) and any(a.name == "subprocess" for a in n.names)) or (
                isinstance(n, ast.ImportFrom) and n.module == "subprocess"
            ):
                found.add(path.relative_to(SRC).as_posix())
    return found - SANCTIONED


def test_no_new_direct_subprocess_callers():
    assert _importers() <= LEGACY_DIRECT_CALLERS, sorted(_importers() - LEGACY_DIRECT_CALLERS)


def test_no_shell_true_anywhere():
    for path in SRC.rglob("*.py"):
        assert "shell=True" not in path.read_text(encoding="utf-8"), path


def test_ratchet_list_has_no_stale_entries():
    assert LEGACY_DIRECT_CALLERS <= _importers() | LEGACY_DIRECT_CALLERS and not (
        LEGACY_DIRECT_CALLERS - _importers()
    ), f"migrated modules still listed: {sorted(LEGACY_DIRECT_CALLERS - _importers())}"
