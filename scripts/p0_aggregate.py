"""Aggregate the pinned P0 measurement artifacts without discarding failures.

Usage: python scripts/p0_aggregate.py /path/to/raw-dir docs/p0/operational-baseline.json
The raw directory is produced by the local P0 measurement protocol documented in
docs/p0/service-scorecard.md. This script never runs scanners or network calls.
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

REVISIONS = {
    "homl": "723b3aa8893e43ac4112ddda99388ede3d6838fe",
    "lethe": "64659a3b66439bb2d298f12373f40dd8a7c19c7a",
    "gitscribe": "c9e7be7288734fb8de1a43661feb65174086ef0a",
}


def percentile(values: list[float], proportion: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * proportion
    lower = math.floor(position)
    upper = math.ceil(position)
    return round(ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower), 2)


def summarize(samples: list[dict], field: str = "ms") -> dict:
    successful = [float(sample[field]) for sample in samples if sample.get("status") == "ok"]
    return {
        "runs": len(samples),
        "successes": len(successful),
        "failures": len(samples) - len(successful),
        "p50": percentile(successful, 0.5) if successful else None,
        "p95": percentile(successful, 0.95) if successful else None,
        "percentiles_over": "successful runs only",
    }


def aggregate(source: Path) -> dict:
    report: dict = {
        "date_utc": "2026-12-16",
        "environment": {
            "platform": "Linux-6.18.58.1-microsoft-standard-WSL2-x86_64-with-glibc2.39",
            "python": "3.13.7",
            "go": "go1.27.4",
            "ruff": "0.17.6",
            "semgrep": "1.181.0",
            "betterleaks": "dev (binary reports no release version)",
            "offline": True,
            "cache": "new process per invocation; OS page cache uncontrolled",
        },
        "index": {},
    }
    for name, sha in REVISIONS.items():
        samples = []
        for n in range(1, 11):
            raw = json.loads((source / f"{name}-{n:02d}.json").read_text())
            index = raw["index"]
            samples.append(
                {
                    "status": "ok" if not raw["failures"] else "error",
                    "index_ms": round(index["index_time_s"] * 1000, 2),
                    "db_mb": index["db_mb"],
                    "peak_rss_mb": index["peak_rss_mb"],
                    "files": index["files"],
                    "symbols": index["symbols"],
                    "call_edges": index["call_edges"],
                    "resolution_rate": index["resolution_rate"],
                    "failures": raw["failures"],
                }
            )
        report["index"][name] = {
            "revision": sha,
            "samples": samples,
            "latency_ms": summarize(samples, "index_ms"),
            "db_mb_p50": percentile([s["db_mb"] for s in samples], 0.5),
            "peak_rss_mb_p50": percentile([s["peak_rss_mb"] for s in samples], 0.5),
        }

    queries = json.loads((source / "queries.json").read_text())
    report["query"] = {
        name: {
            "term": data["query"],
            "samples": data["samples"],
            "latency_ms": summarize(data["samples"]),
        }
        for name, data in queries.items()
    }
    startup = json.loads((source / "startup.json").read_text())
    report["startup"] = {
        name: {"samples": samples, "latency_ms": summarize(samples)}
        for name, samples in startup.items()
    }
    scanners = json.loads((source / "scanners.json").read_text())
    report["scanners"] = {
        name: {"samples": samples, "latency_ms": summarize(samples)}
        for name, samples in scanners.items()
        if isinstance(samples, list)
    }
    report["scanners"]["osv-scanner"] = scanners["osv-scanner"]
    hooks = json.loads((source / "hooks.json").read_text())
    report["hook"] = {
        "samples": hooks,
        "without_hook_ms": summarize([p["no_hook"] for p in hooks]),
        "with_hook_ms": summarize([p["hook"] for p in hooks]),
        "paired_added_ms": summarize(
            [
                {
                    "status": "ok"
                    if p["hook"]["status"] == p["no_hook"]["status"] == "ok"
                    else "error",
                    "ms": round(p["hook"]["ms"] - p["no_hook"]["ms"], 2),
                }
                for p in hooks
            ]
        ),
    }
    return report


if __name__ == "__main__":
    raw_dir, destination = map(Path, sys.argv[1:3])
    destination.write_text(json.dumps(aggregate(raw_dir), indent=2) + "\n")
