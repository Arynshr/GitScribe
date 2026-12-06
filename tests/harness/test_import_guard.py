"""Hardline 6: nothing heavy loads at CLI import. Static (stdlib) + runtime check."""

from __future__ import annotations

import importlib.util
import subprocess  # noqa: S404
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HEAVY = ("torch", "sentence_transformers", "langchain", "langchain_core", "langchain_groq",
         "langgraph", "pydantic_ai", "numpy")
ENTRIES = ("gitscribe.validation.cli", "gitscribe.cli")


def _graph():
    spec = importlib.util.spec_from_file_location("import_graph", ROOT / "scripts" / "import_graph.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.mark.parametrize("entry", ENTRIES)
def test_no_heavy_package_reachable_statically(entry):
    hits = _graph().heavy_hits(entry)
    assert not hits, {k: " -> ".join(v) for k, v in hits.items()}


def test_no_heavy_package_loaded_at_runtime():
    code = (
        "import sys, gitscribe.validation.cli\n"
        f"bad = [m for m in {HEAVY!r} if m in sys.modules]\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120, check=False,
        cwd=ROOT, env={**__import__("os").environ, "PYTHONPATH": str(ROOT / "src")},
    )
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout.strip() == "", f"heavy modules imported at CLI load: {out.stdout.strip()}"
