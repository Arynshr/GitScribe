"""Operational reports disclose the environment and measurement method."""

import importlib.util
from pathlib import Path


def _module():
    path = Path(__file__).resolve().parents[1] / "scripts" / "quality_report.py"
    spec = importlib.util.spec_from_file_location("quality_report", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_environment_discloses_cache_and_go_front_door():
    report = _module().operational_environment(cache_state="os-warm", go_mode="passthrough")
    assert report["cache_state"] == "os-warm"
    assert report["go_mode"] == "passthrough"
    assert report["python"] and report["platform"]


def test_latency_summary_keeps_failures_out_of_percentiles():
    summary = _module().latency_summary([{"ms": 10}, {"error": "timeout"}, {"ms": 30}])
    assert summary["n"] == 2 and summary["failures"] == 1
    assert summary["p50_ms"] == 20 and summary["p95_ms"] == 29
