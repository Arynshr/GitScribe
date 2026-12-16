"""Thresholds ratchet (instructions.md section 4 "Config"): undocumented threshold-like schema fields and
threshold numbers scattered outside the config schema may be paid down but never grow. The baseline
is docs/p3/threshold_audit.json, produced by scripts/threshold_audit.py."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _audit():
    spec = importlib.util.spec_from_file_location("threshold_audit", ROOT / "scripts" / "threshold_audit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.audit()


def _baseline():
    return json.loads((ROOT / "docs" / "p3" / "threshold_audit.json").read_text(encoding="utf-8"))


def test_no_new_undocumented_threshold_fields_in_the_schema():
    new = set(_audit()["undocumented_schema_fields"]) - set(_baseline()["undocumented_schema_fields"])
    assert not new, (
        f"new threshold-like config field(s) without Field(description=...): {sorted(new)}. "
        "Document the default (what it is, unit, why that value)."
    )


def test_no_new_threshold_numbers_outside_the_config_schema():
    now, base = _audit()["scattered_numbers"], _baseline()["scattered_numbers"]
    grown = {f: len(v) - len(base.get(f, [])) for f, v in now.items() if len(v) > len(base.get(f, []))}
    assert not grown, (
        f"threshold-like numeric constants added outside config_schema.py: {grown}. "
        "Put the value in the pydantic schema with a documented default, or (if it is a true internal "
        "constant) regenerate the baseline in a reviewed change: python scripts/threshold_audit.py --write"
    )


def test_scattered_total_does_not_exceed_the_baseline():
    # paying a debt down is welcome; regenerate the baseline afterwards so the ratchet tightens
    assert _audit()["scattered_count"] <= _baseline()["scattered_count"]
