import json

import pytest

from gitscribe import quality as q


def test_edge_metrics_separates_wrong_from_missing_and_spurious():
    truth = {"a": "X", "b": "Y", "c": None, "d": "Z"}
    pred = {"a": "X", "b": "WRONG", "c": "ghost", "d": None}
    m = q.edge_metrics(pred, truth)
    assert m["resolvable"] == 3 and m["resolved"] == 3 and m["correct"] == 1
    assert m["wrong"] == ["b"] and m["spurious"] == ["c"]
    assert m["precision"] == pytest.approx(0.3333, abs=1e-4) and m["recall"] == pytest.approx(0.3333, abs=1e-4)


def test_precision_recall_and_per_class():
    pred = [("a.py", "S101"), ("a.py", "S102"), ("b.py", "S101")]
    exp = [("a.py", "S101"), ("c.py", "S102")]
    assert q.precision_recall(pred, exp) == {"tp": 1, "fp": 2, "fn": 1, "precision": 0.3333, "recall": 0.5, "f1": 0.4}
    per = q.per_class(pred, exp)
    assert per["S101"]["tp"] == 1 and per["S102"]["fn"] == 1
    assert q.precision_recall([], [])["precision"] is None


def test_roc_auc():
    assert q.roc_auc([0.1, 0.2, 0.8, 0.9], [False, False, True, True]) == 1.0
    assert q.roc_auc([0.9, 0.8, 0.2, 0.1], [False, False, True, True]) == 0.0
    assert q.roc_auc([0.5, 0.5], [False, True]) == 0.5  # ties count half
    assert q.roc_auc([0.5, 0.6], [True, True]) is None


def test_accuracy_at_threshold():
    m = q.accuracy_at([0.1, 0.6, 0.7, 0.2], [False, True, False, True], 0.5)
    assert (m["tp"], m["fp"], m["fn"], m["tn"]) == (1, 1, 1, 1) and m["accuracy"] == 0.5


def test_paired_comparison_reports_noise_honestly():
    noisy = q.paired_comparison([1, 2, 3, 4], [1.1, 1.9, 3.1, 3.9])
    assert noisy["verdict"] == "noise"
    better = q.paired_comparison(list(range(12)), [x + 1 for x in range(12)])
    assert better["verdict"] == "improved" and better["sign_test_p"] < 0.05
    worse = q.paired_comparison([x + 1 for x in range(12)], list(range(12)))
    assert worse["verdict"] == "regressed"
    with pytest.raises(ValueError):
        q.paired_comparison([1], [1, 2])


def test_evaluate_risk_and_verify_from_jsonl(tmp_path):
    risk = tmp_path / "risk.jsonl"
    risk.write_text("\n".join(json.dumps(r) for r in (
        {"id": 1, "score": 0.9, "label": "high"}, {"id": 2, "score": 0.2, "label": "low"},
        {"id": 3, "score": 0.7, "label": True}, {"id": 4, "score": 0.4, "label": "low"},
    )) + "\n\n")
    out = q.evaluate_risk(q.read_jsonl(risk), threshold=0.5)
    assert out["auc"] == 1.0 and out["at_threshold"]["accuracy"] == 1.0
    ver = tmp_path / "verify.jsonl"
    ver.write_text(json.dumps({
        "id": "p1", "predicted": [{"file": "a.py", "rule": "S101"}, {"file": "a.py", "rule": "F401"}],
        "expected": [{"file": "a.py", "rule": "S101"}],
    }) + "\n")
    res = q.evaluate_verify(q.read_jsonl(ver))
    assert res["overall"]["precision"] == 0.5 and res["per_rule"]["F401"]["fp"] == 1
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{nope\n")
    with pytest.raises(ValueError, match="bad.jsonl:1"):
        q.read_jsonl(bad)


def test_unset_thresholds_never_pass_or_fail_by_accident():
    assert q.check_thresholds({"precision": 0.9}, {"precision": None, "recall": None, "_note": "x"}) == []
    assert q.check_thresholds({"precision": 0.9}, {"precision": 0.95}) == ["precision: 0.9 < required 0.95"]
    assert "no measurement" in q.check_thresholds({}, {"recall": 0.5})[0]
