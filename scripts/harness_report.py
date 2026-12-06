#!/usr/bin/env python3
"""Run the P1 harness and write docs/p1/harness_report.json (P1 exit artifact).

  python scripts/harness_report.py                 # run + report
  python scripts/harness_report.py --update-golden # also (re)record golden baselines

Reports per-test outcomes grouped by marker. XPASS of a known_defect means the
defect is fixed: remove its xfail. Output is produced only by this script.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess  # noqa: S404 - tooling script, argv list, no shell
import sys
import tempfile
import xml.etree.ElementTree as ET  # noqa: S405 - parsing our own junit file
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-golden", action="store_true")
    ap.add_argument("--out", default=str(ROOT / "docs" / "p1" / "harness_report.json"))
    a = ap.parse_args()

    env = {**os.environ}
    if a.update_golden:
        env["GITSCRIBE_UPDATE_GOLDEN"] = "1"
    with tempfile.TemporaryDirectory() as td:
        xml = Path(td) / "junit.xml"
        proc = subprocess.run(  # noqa: S603
            [sys.executable, "-m", "pytest", "tests/harness", "-q", "-rxXs",
             f"--junitxml={xml}", "-p", "no:cacheprovider"],
            cwd=ROOT, env=env, check=False,
        )
        if not xml.exists():
            print("pytest produced no junit file", file=sys.stderr)
            return proc.returncode or 2
        tree = ET.parse(xml)  # noqa: S314

    cases = []
    for tc in tree.iter("testcase"):
        outcome, reason = "passed", ""
        for child in tc:
            if child.tag in ("failure", "error"):
                outcome, reason = "failed", (child.get("message") or "")[:200]
            elif child.tag == "skipped":
                kind = child.get("type", "")
                outcome = "xfail" if "xfail" in kind or "xfail" in (child.get("message") or "") else "skipped"
                reason = (child.get("message") or "")[:200]
        cases.append({"test": f"{tc.get('classname')}::{tc.get('name')}", "outcome": outcome, "reason": reason})
    cases.sort(key=lambda c: c["test"])

    summary: dict[str, int] = {}
    for c in cases:
        summary[c["outcome"]] = summary.get(c["outcome"], 0) + 1
    report = {
        "schema": 1,
        "env": {"python": sys.version.split()[0], "platform": platform.platform()},
        "summary": summary,
        "cases": cases,
    }
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}: {summary}")
    return 0 if summary.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
