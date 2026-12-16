#!/usr/bin/env python3
"""Where do thresholds live? (instructions.md: every threshold, limit and default lives in one pydantic
schema with a documented default; no magic numbers.)

Static (AST), no imports of gitscribe, no pydantic needed. Two findings:
  undocumented_schema_fields  threshold-like fields in core/config_schema.py without Field(description=...)
  scattered_numbers           numeric constants named like thresholds, or compared against a threshold-like
                              name, OUTSIDE the schema: candidates to move into config
The committed result (docs/p3/threshold_audit.json) is a RATCHET: tests/harness/test_threshold_ratchet.py
fails if either list grows. Regenerate only after a reviewed improvement:
    python scripts/threshold_audit.py --write
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src" / "gitscribe"
SCHEMA = SRC / "core" / "config_schema.py"
OUT = ROOT / "docs" / "p3" / "threshold_audit.json"
NAME = re.compile(r"(threshold|max_|min_|limit|timeout|budget|ratio|cutoff|retries|top_k|weight|_cap\b|_k\b)", re.I)


def _is_number(node: ast.AST) -> bool:
    return isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool)


def schema_fields(path: Path = SCHEMA) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    missing = []
    for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
        for node in cls.body:
            if not (isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)):
                continue
            if not NAME.search(node.target.id):
                continue
            v = node.value
            documented = (
                isinstance(v, ast.Call)
                and getattr(v.func, "id", getattr(v.func, "attr", "")) == "Field"
                and any(k.arg == "description" for k in v.keywords)
            )
            if not documented:
                missing.append(f"{cls.name}.{node.target.id}")
    return sorted(missing)


def _name_of(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    if isinstance(node, ast.Call):
        return _name_of(node.func)
    return None


def scattered_numbers(src: Path = SRC) -> dict[str, list[dict]]:
    found: dict[str, list[dict]] = {}
    for path in sorted(src.rglob("*.py")):
        if path == SCHEMA or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(src).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        hits: list[dict] = []
        for node in tree.body:  # module-level constants
            if isinstance(node, ast.Assign) and _is_number(node.value):
                for t in node.targets:
                    if isinstance(t, ast.Name) and t.id.isupper() and NAME.search(t.id):
                        hits.append({"line": node.lineno, "name": t.id, "value": node.value.value})
        for node in ast.walk(tree):  # comparisons against threshold-like names
            if isinstance(node, ast.Compare):
                operands = [node.left, *node.comparators]
                for left, right in zip(operands, operands[1:], strict=False):
                    for a, b in ((left, right), (right, left)):
                        n = _name_of(a)
                        if n and NAME.search(n) and _is_number(b) and b.value not in (0, 1, -1):
                            hits.append({"line": node.lineno, "name": n, "value": b.value})
        if hits:
            found[rel] = sorted(({tuple(h.items()) for h in hits}), key=lambda t: dict(t)["line"])
            found[rel] = [dict(t) for t in found[rel]]
    return found


def audit() -> dict:
    scattered = scattered_numbers()
    return {
        "_note": "Produced by scripts/threshold_audit.py; a ratchet, never hand-edited. See the script docstring.",
        "undocumented_schema_fields": schema_fields(),
        "scattered_numbers": scattered,
        "scattered_count": sum(len(v) for v in scattered.values()),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--write", action="store_true", help=f"write {OUT.relative_to(ROOT)}")
    args = ap.parse_args()
    result = audit()
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    if args.write:
        OUT.write_text(text, encoding="utf-8")
        print(f"wrote {OUT.relative_to(ROOT)}: {len(result['undocumented_schema_fields'])} undocumented schema "
              f"field(s), {result['scattered_count']} scattered number(s) in {len(result['scattered_numbers'])} file(s)")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
