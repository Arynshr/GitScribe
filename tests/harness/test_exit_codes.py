"""Exit-code contract (docs/contracts/exit-codes.md)."""

from __future__ import annotations

from gitscribe.exit_codes import ExitCode


def test_values_are_frozen():
    assert {c.name: int(c) for c in ExitCode} == {"OK": 0, "FAILURE": 1, "USAGE": 2, "POLICY_BLOCK": 10}


def test_policy_block_is_outside_the_shell_signal_and_not_found_ranges():
    # hooks treat 124/126/127/129/13x/14x as infrastructure; 10 must never collide
    assert int(ExitCode.POLICY_BLOCK) not in {124, 126, 127, 129, *range(130, 150)}
