"""Documented CLI exit-code contract (see docs/contracts/exit-codes.md).

Frozen at the values the CLI already uses; new codes may be added but these
never change meaning. Hooks map infrastructure failures to a warning + exit 0
(security.md section 9); only FAILURE from a policy verdict blocks.
"""

from enum import IntEnum


class ExitCode(IntEnum):
    OK = 0
    FAILURE = 1  # command failed, or a configured policy verdict blocks
    USAGE = 2  # bad arguments, missing paths, external tool errors
