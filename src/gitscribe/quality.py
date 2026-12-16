"""Quality-evidence metrics (phase.md P3, instructions.md section 6).

Pure functions, stdlib only, deterministic. They turn recorded outputs plus labels into numbers;
they never call a model and never read the network. Thresholds are fixed in a committed file
*before* measuring (`docs/p3/quality_thresholds.json`): this module only computes.

Label files are JSON Lines, one object per line:
  risk:   {"id": "pr-123", "score": 0.82, "label": "high"}        label in {"high","low"} or true/false
  verify: {"id": "pr-123", "predicted": [{"file": "a.py", "rule": "S101"}],
           "expected":  [{"file": "a.py", "rule": "S101"}]}
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from pathlib import Path


def _ratio(num: float, den: float) -> float | None:
    return round(num / den, 4) if den else None


def edge_metrics(predicted: dict[tuple, str | None], truth: dict[tuple, str | None]) -> dict:
    """Call-graph resolution against ground truth.

    Both map a call site key (any hashable) to the symbol it resolves to, or None when it must stay
    unresolved (external, dynamic or genuinely ambiguous).
      precision = resolved edges that point at the right symbol / resolved edges
      recall    = truth-resolvable edges resolved correctly   / truth-resolvable edges
      wrong     = resolved to the WRONG symbol (the dangerous kind)
      spurious  = resolved although the truth is "unresolvable"
    """
    resolvable = {k for k, v in truth.items() if v is not None}
    resolved = {k for k, v in predicted.items() if v is not None}
    correct = {k for k in resolved if truth.get(k) is not None and predicted[k] == truth[k]}
    wrong = {k for k in resolved if truth.get(k) is not None and predicted[k] != truth[k]}
    spurious = {k for k in resolved if k in truth and truth[k] is None}
    return {
        "call_sites": len(truth),
        "resolvable": len(resolvable),
        "resolved": len(resolved),
        "correct": len(correct),
        "wrong": sorted(map(str, wrong)),
        "spurious": sorted(map(str, spurious)),
        "precision": _ratio(len(correct), len(resolved)),
        "recall": _ratio(len(correct), len(resolvable)),
    }


def precision_recall(predicted: Iterable, expected: Iterable) -> dict:
    p, e = set(predicted), set(expected)
    tp = len(p & e)
    prec, rec = _ratio(tp, len(p)), _ratio(tp, len(e))
    f1 = None if prec is None or rec is None or (prec + rec) == 0 else round(2 * prec * rec / (prec + rec), 4)
    return {"tp": tp, "fp": len(p - e), "fn": len(e - p), "precision": prec, "recall": rec, "f1": f1}


def per_class(predicted: Iterable[tuple], expected: Iterable[tuple], class_index: int = -1) -> dict[str, dict]:
    """precision/recall per class (e.g. per rule id). Items are tuples; `class_index` picks the class."""
    p, e = list(predicted), list(expected)
    classes = sorted({str(x[class_index]) for x in (*p, *e)})
    return {
        c: precision_recall(
            [x for x in p if str(x[class_index]) == c], [x for x in e if str(x[class_index]) == c]
        )
        for c in classes
    }


def roc_auc(scores: Sequence[float], positives: Sequence[bool]) -> float | None:
    """Area under the ROC curve by the rank-sum statistic (ties counted half). None if one class is empty."""
    pos = [s for s, y in zip(scores, positives, strict=True) if y]
    neg = [s for s, y in zip(scores, positives, strict=True) if not y]
    if not pos or not neg:
        return None
    wins = sum(1.0 if p > n else 0.5 if p == n else 0.0 for p in pos for n in neg)
    return round(wins / (len(pos) * len(neg)), 4)


def accuracy_at(scores: Sequence[float], positives: Sequence[bool], threshold: float) -> dict:
    pred = [s >= threshold for s in scores]
    tp = sum(1 for p, y in zip(pred, positives, strict=True) if p and y)
    fp = sum(1 for p, y in zip(pred, positives, strict=True) if p and not y)
    fn = sum(1 for p, y in zip(pred, positives, strict=True) if not p and y)
    tn = len(pred) - tp - fp - fn
    return {
        "threshold": threshold, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
        "accuracy": _ratio(tp + tn, len(pred)),
        "precision": _ratio(tp, tp + fp),
        "recall": _ratio(tp, tp + fn),
    }


def paired_comparison(before: Sequence[float], after: Sequence[float]) -> dict:
    """Same items measured twice. Reports the mean difference and an exact two-sided sign test, so a
    difference that the per-item noise could produce is reported as noise, not as an improvement."""
    if len(before) != len(after):
        raise ValueError("paired samples must have equal length")
    diffs = [a - b for b, a in zip(before, after, strict=True)]
    wins, losses = sum(d > 0 for d in diffs), sum(d < 0 for d in diffs)
    n = wins + losses
    p = None
    if n:
        tail = sum(math.comb(n, k) for k in range(0, min(wins, losses) + 1)) / 2**n
        p = round(min(1.0, 2 * tail), 4)
    return {
        "n": len(diffs), "wins": wins, "losses": losses, "ties": len(diffs) - n,
        "mean_diff": round(sum(diffs) / len(diffs), 6) if diffs else None,
        "sign_test_p": p,
        "verdict": "noise" if p is None or p > 0.05 else ("improved" if wins > losses else "regressed"),
    }


def _label_to_bool(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"high", "true", "1", "yes", "risky"}


def read_jsonl(path: str | Path) -> list[dict]:
    rows = []
    for n, raw in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), 1):
        if raw.strip():
            try:
                rows.append(json.loads(raw))
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}:{n}: not valid JSON ({exc.msg})") from exc
    return rows


def evaluate_risk(rows: list[dict], threshold: float | None = None) -> dict:
    scores = [float(r["score"]) for r in rows]
    labels = [_label_to_bool(r["label"]) for r in rows]
    out = {"n": len(rows), "positives": sum(labels), "auc": roc_auc(scores, labels)}
    if threshold is not None:
        out["at_threshold"] = accuracy_at(scores, labels, threshold)
    return out


def evaluate_verify(rows: list[dict]) -> dict:
    predicted = [(r["id"], x["file"], x["rule"]) for r in rows for x in r.get("predicted", [])]
    expected = [(r["id"], x["file"], x["rule"]) for r in rows for x in r.get("expected", [])]
    return {
        "n": len(rows),
        "overall": precision_recall(predicted, expected),
        "per_rule": per_class(predicted, expected),
    }


def check_thresholds(metrics: dict, thresholds: dict) -> list[str]:
    """Failures of `metrics` against committed minimums. A null threshold means "not set yet" and is
    skipped, so an unmeasured metric never passes or fails by accident."""
    failures = []
    for name, minimum in thresholds.items():
        if minimum is None or name.startswith("_"):
            continue
        value = metrics.get(name)
        if value is None:
            failures.append(f"{name}: no measurement (required >= {minimum})")
        elif value < minimum:
            failures.append(f"{name}: {value} < required {minimum}")
    return failures
