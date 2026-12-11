"""Batch C: `review.ignore` never hides security findings."""

from __future__ import annotations

from types import SimpleNamespace as N

from gitscribe.core.analysis import review_ignore as ri

FINDINGS = [
    N(file="/r/src/a.py", code="E501"), N(file="/r/src/gen/b.py", code="F401"),
    N(file="/r/tests/t.py", code="S101"), N(file="/r/src/c.py", code="S608"),
    N(file="/r/src/d.py", code="D100"), N(file="/r/src/e.py", code="E402"),
]


def test_paths_and_rules_filter_non_security_findings():
    kept, ignored, warnings = ri.filter_findings(
        FINDINGS, {"paths": ["src/gen", "tests/*"], "rules": ["E5", "d"]}, "/r"
    )
    assert sorted(f.code for f in kept) == ["E402", "S101", "S608"] and ignored == 3 and not warnings


def test_security_rules_in_the_ignore_list_are_rejected_with_a_warning():
    kept, _, warnings = ri.filter_findings(FINDINGS, {"rules": ["S608", "S"]}, "/r")
    assert {"S101", "S608"} <= {f.code for f in kept}
    assert warnings and "S608" in warnings[0] and "noqa" in warnings[0]


def test_no_config_changes_nothing():
    assert ri.filter_findings(FINDINGS, None, "/r")[0] == FINDINGS
    diff = {"src/gen/x.py": "d", "src/a.py": "d"}
    assert ri.filter_diff_files(diff, None) == diff
    assert ri.filter_diff_files(diff, {"paths": ["src/gen"]}) == {"src/a.py": "d"}


def test_schema_defaults():
    from gitscribe.core.config_schema import ReviewConfig

    assert ReviewConfig().ignore.paths == [] and ReviewConfig().ignore.rules == []
