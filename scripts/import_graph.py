#!/usr/bin/env python3
"""Static import-reachability for the CLI cold path (phase.md P2, hardline 6).

Follows only MODULE-LEVEL imports (not those inside functions or
`if TYPE_CHECKING`), starting from an entry module, and reports which heavy
third-party packages are reachable and through which chain. Stdlib only, so it
works with no dependencies installed.

  python scripts/import_graph.py [--entry gitscribe.validation.cli] [--json]
Exit 1 if any HEAVY package is reachable (used by tests/harness/test_import_guard.py).
"""

from __future__ import annotations

import argparse
import ast
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
HEAVY = (
    "torch", "sentence_transformers", "transformers", "langchain", "langchain_core",
    "langchain_groq", "langgraph", "pydantic_ai", "openai", "numpy", "scipy", "sklearn",
)


def _module_path(mod: str) -> Path | None:
    base = SRC.joinpath(*mod.split("."))
    if (base / "__init__.py").is_file():
        return base / "__init__.py"
    if base.with_suffix(".py").is_file():
        return base.with_suffix(".py")
    return None


def _is_type_checking(node: ast.If) -> bool:
    t = node.test
    return (isinstance(t, ast.Name) and t.id == "TYPE_CHECKING") or (
        isinstance(t, ast.Attribute) and t.attr == "TYPE_CHECKING"
    )


def module_level_imports(path: Path, mod: str) -> list[str]:
    """Absolute dotted names imported at module level (incl. try/if bodies)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    pkg = mod if path.name == "__init__.py" else mod.rpartition(".")[0]
    out: list[str] = []

    def visit(body: list[ast.stmt]) -> None:
        for n in body:
            if isinstance(n, ast.Import):
                out.extend(a.name for a in n.names)
            elif isinstance(n, ast.ImportFrom):
                base = n.module or ""
                if n.level:
                    parts = pkg.split(".")
                    parts = parts[: len(parts) - (n.level - 1)]
                    base = ".".join([*parts, *([base] if base else [])])
                out.append(base)
                out.extend(f"{base}.{a.name}" for a in n.names)  # submodule imports
            elif isinstance(n, ast.If):
                if not _is_type_checking(n):
                    visit(n.body)
                visit(n.orelse)
            elif isinstance(n, ast.Try):
                for blk in (n.body, n.orelse, n.finalbody, *[h.body for h in n.handlers]):
                    visit(blk)

    visit(tree.body)
    return out


def reach(entry: str) -> dict[str, list[str]]:
    """Map every reachable module (internal and third-party top-level) to the chain that reaches it."""
    seen: dict[str, list[str]] = {entry: [entry]}
    stack = [entry]
    while stack:
        mod = stack.pop()
        path = _module_path(mod)
        if path is None:
            continue
        for imp in module_level_imports(path, mod):
            # a dotted import also executes every parent package's __init__
            parts = imp.split(".")
            for i in range(1, len(parts) + 1):
                name = ".".join(parts[:i])
                if name not in seen:
                    seen[name] = [*seen[mod], name]
                    if name.split(".")[0] == "gitscribe":
                        stack.append(name)
    return seen


def heavy_hits(entry: str) -> dict[str, list[str]]:
    r = reach(entry)
    hits: dict[str, list[str]] = {}
    for name, chain in r.items():
        top = name.split(".")[0]
        if top in HEAVY and top not in hits:
            hits[top] = chain
    return hits


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--entry", default="gitscribe.validation.cli")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    hits = heavy_hits(a.entry)
    if a.json:
        print(json.dumps(hits, indent=2, sort_keys=True))
    else:
        for pkg, chain in sorted(hits.items()):
            print(f"{pkg}: " + " -> ".join(chain))
        print(f"{len(hits)} heavy package(s) reachable at import time from {a.entry}")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
