#!/usr/bin/env python3
"""P0 baseline profiler (phase.md P0, instructions.md section 6).

Measures, on the machine it runs on: per-command cold start, import cost of
candidate heavy dependencies, installed size per distribution, peak RSS.
Writes docs/p0/baseline.json. Results are produced ONLY by this script;
never hand-edit the output. Failures are recorded as errors, never as zeros.

Usage: python scripts/p0_profile.py [--runs 5] [--out docs/p0/baseline.json]
"""

from __future__ import annotations

import argparse
import json
import platform
import statistics
import subprocess
import sys
import time
from importlib import metadata
from pathlib import Path

COMMANDS = ["--help", "index --help", "query --help", "verify --help", "generate --help"]
CANDIDATES = [
    "numpy", "onnxruntime", "tokenizers", "langchain", "langchain_core",
    "langchain_groq", "langgraph", "pydantic_ai", "typer", "rich", "yaml", "pydantic",
]
TIMEOUT = 120


def _run(code: str) -> dict:
    """Run `python -c code`; return wall ms, peak RSS (KB) of child, or error."""
    t0 = time.perf_counter()
    try:
        p = subprocess.run(  # noqa: S603
            [sys.executable, "-c", code], capture_output=True, text=True,
            timeout=TIMEOUT, check=False,
        )
    except subprocess.TimeoutExpired:
        return {"error": "timeout"}
    ms = (time.perf_counter() - t0) * 1000
    if p.returncode != 0:
        return {"error": (p.stderr.strip().splitlines() or ["nonzero exit"])[-1][:200]}
    return {"ms": round(ms, 1)}


def _summ(samples: list[dict]) -> dict:
    ok = [s["ms"] for s in samples if "ms" in s]
    if not ok:
        return {"error": samples[0].get("error", "unknown") if samples else "no samples"}
    return {
        "median_ms": round(statistics.median(ok), 1),
        "min_ms": min(ok),
        "max_ms": max(ok),
        "n": len(ok),
    }


def cold_start(runs: int) -> dict:
    out = {}
    for cmd in COMMANDS:
        argv = ["gitscribe", *cmd.split()]
        code = (
            f"import sys; sys.argv={argv!r}\n"
            "from gitscribe.validation.cli import app\n"
            "try: app()\nexcept SystemExit: pass"
        )
        out[cmd] = _summ([_run(code) for _ in range(runs)])
    return out


def import_cost(runs: int) -> dict:
    out = {"baseline_interpreter": _summ([_run("pass") for _ in range(runs)])}
    for mod in CANDIDATES:
        out[mod] = _summ([_run(f"import {mod}") for _ in range(runs)])
    out["gitscribe.validation.cli"] = _summ(
        [_run("import gitscribe.validation.cli") for _ in range(runs)]
    )
    return out


def install_size() -> dict:
    rows = []
    for d in metadata.distributions():
        try:
            size = sum(
                (Path(d.locate_file(f)).stat().st_size for f in (d.files or [])
                 if Path(d.locate_file(f)).is_file()),
            )
        except OSError:
            continue
        rows.append({"name": d.metadata["Name"], "version": d.version, "bytes": size})
    rows.sort(key=lambda r: r["bytes"], reverse=True)
    return {"total_bytes": sum(r["bytes"] for r in rows), "top20": rows[:20], "count": len(rows)}


def peak_rss_import() -> dict:
    code = (
        "import gitscribe.validation.cli\n"
        "import resource\n"
        "print(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)"
    )
    p = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True,
        timeout=TIMEOUT, check=False,
    )
    if p.returncode != 0:
        return {"error": "import failed"}
    rss = int(p.stdout.strip())
    kb = rss // 1024 if sys.platform == "darwin" else rss
    return {"peak_rss_kb_posix": kb}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--out", default="docs/p0/baseline.json")
    a = ap.parse_args()
    result = {
        "schema": 1,
        "env": {"python": sys.version, "platform": platform.platform()},
        "cold_start": cold_start(a.runs),
        "import_cost": import_cost(a.runs),
        "install_size": install_size(),
        "peak_rss": peak_rss_import(),
    }
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
