#!/usr/bin/env python3
"""Quality + operational evidence for the index and (optionally) risk / verify labels.

    python scripts/quality_report.py --repo PATH [--risk risk.jsonl] [--verify verify.jsonl]
                                     [--risk-threshold 0.5] [--embeddings] [--write]

* Indexes PATH into a THROWAWAY state dir (your real index is never touched) and reports: files, symbols,
  call edges, resolution rate by confidence, file dependencies, import cycles, index time, DB size,
  peak RSS (POSIX).
* --risk / --verify evaluate recorded outputs against labels (formats in src/gitscribe/quality.py): ROC AUC,
  accuracy at a threshold, verify precision/recall overall and per rule.
* Compares against docs/p3/quality_thresholds.json (null = not set). Exit 1 if a set minimum is missed.
* --write stores the result at docs/p3/quality_report.json. Results files are produced only by this
  script; never hand-edit one. Synthetic data never justifies a shipping decision: point --repo at pinned
  real repositories.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))


def operational_environment(*, cache_state: str, go_mode: str) -> dict:
    """Disclose the conditions needed to interpret local timings."""
    return {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "cache_state": cache_state,
        "go_mode": go_mode,
    }


def latency_summary(samples: list[dict]) -> dict:
    """Linear-interpolated percentiles over successful, externally timed runs."""
    values = sorted(float(s["ms"]) for s in samples if "ms" in s)

    def percentile(fraction: float) -> float | None:
        if not values:
            return None
        position = (len(values) - 1) * fraction
        low = int(position)
        return round(
            values[low] + (values[min(low + 1, len(values) - 1)] - values[low]) * (position - low),
            3,
        )

    return {
        "n": len(values),
        "failures": len(samples) - len(values),
        "p50_ms": percentile(0.5),
        "p95_ms": percentile(0.95),
    }


def _peak_rss_mb() -> float | None:
    try:
        import resource

        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)
    except ImportError:
        return None


def index_metrics(repo: Path, with_embeddings: bool) -> dict:
    state = tempfile.mkdtemp(prefix="gitscribe-quality-")
    os.environ["GITSCRIBE_STATE_DIR"] = state  # must be set before gitscribe is imported
    from gitscribe.core.indexer import index_store

    if not with_embeddings:
        index_store.embed_symbols = (
            lambda syms, cfg: []
        )  # structural metrics only; no model, no download

    cwd = os.getcwd()
    os.chdir(repo)
    try:
        start = time.perf_counter()
        result = index_store.reindex(
            ".", {"embedding": {"provider": "local", "model": "default"}}, force=True
        )
        elapsed = time.perf_counter() - start
        conn = index_store._get_connection()
        symbols = conn.execute("SELECT COUNT(*) FROM symbols WHERE kind != 'import'").fetchone()[0]
        conn.close()
        stats = index_store.resolution_stats()
        cycles = index_store.import_cycles()
    finally:
        os.chdir(cwd)
    db = Path(index_store.INDEX_DB_PATH)
    return {
        "repo": str(repo),
        "files": result.files_changed + result.files_skipped,
        "symbols": symbols,
        "index_time_s": round(elapsed, 3),
        "db_mb": round(db.stat().st_size / (1024 * 1024), 3) if db.exists() else None,
        "peak_rss_mb": _peak_rss_mb(),
        "partial": result.partial,
        "call_edges": stats["call_edges"],
        "resolution_rate": stats["resolution_rate"],
        "by_confidence": stats["by_confidence"],
        "file_dependencies": stats["file_dependencies"],
        "import_cycles": len(cycles),
        "embeddings": with_embeddings,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--repo", type=Path, default=ROOT / "src")
    ap.add_argument("--risk", type=Path)
    ap.add_argument("--verify", type=Path)
    ap.add_argument("--risk-threshold", type=float)
    ap.add_argument(
        "--thresholds", type=Path, default=ROOT / "docs" / "p3" / "quality_thresholds.json"
    )
    ap.add_argument(
        "--embeddings",
        action="store_true",
        help="also compute embeddings (needs the extra and a cached model)",
    )
    ap.add_argument(
        "--cache-state",
        choices=("process-cold", "os-warm", "model-warm", "unknown"),
        default="unknown",
    )
    ap.add_argument(
        "--go-mode", choices=("python", "passthrough", "daemon", "not-tested"), default="not-tested"
    )
    ap.add_argument(
        "--latency-samples", type=Path, help="JSONL with externally measured {ms} or {error} rows"
    )
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()

    report: dict = {
        "environment": operational_environment(cache_state=args.cache_state, go_mode=args.go_mode),
        "index": index_metrics(args.repo.resolve(), args.embeddings),
    }
    if args.latency_samples:
        from gitscribe.quality import read_jsonl

        report["latency"] = latency_summary(read_jsonl(args.latency_samples))
    from gitscribe import quality

    flat = {"resolution_rate": report["index"]["resolution_rate"]}
    if args.risk:
        report["risk"] = quality.evaluate_risk(quality.read_jsonl(args.risk), args.risk_threshold)
        flat["risk_auc"] = report["risk"]["auc"]
    if args.verify:
        report["verify"] = quality.evaluate_verify(quality.read_jsonl(args.verify))
        flat["verify_precision"] = report["verify"]["overall"]["precision"]
        flat["verify_recall"] = report["verify"]["overall"]["recall"]
    thresholds = (
        json.loads(args.thresholds.read_text(encoding="utf-8")) if args.thresholds.exists() else {}
    )
    report["thresholds_file"] = str(args.thresholds)
    report["failures"] = quality.check_thresholds(flat, thresholds)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    if args.write:
        out = ROOT / "docs" / "p3" / "quality_report.json"
        out.write_text(text, encoding="utf-8")
        print(f"wrote {out.relative_to(ROOT)}")
    else:
        sys.stdout.write(text)
    for failure in report["failures"]:
        print(f"THRESHOLD MISSED: {failure}", file=sys.stderr)
    return 1 if report["failures"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
