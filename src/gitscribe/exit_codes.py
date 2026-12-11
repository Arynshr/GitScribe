"""Documented CLI exit-code contract (see docs/contracts/exit-codes.md).

0-2 keep the values the CLI already used; they never change meaning. 10 is
new: it is the only code that means "a configured policy verdict blocks".
Everything else non-zero is a command or infrastructure failure. Hooks block
only on POLICY_BLOCK and fail open on every other non-zero exit
(security.md section 9).
"""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    FAILURE = 1  # command failed: bad state, crash, bad config, missing tool (infrastructure)
    USAGE = 2  # bad arguments, missing paths, external tool errors
    POLICY_BLOCK = 10  # a configured policy verdict blocks (verify gate FAIL, hooks.*.block_on_risk)
