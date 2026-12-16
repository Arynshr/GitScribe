from __future__ import annotations

from gitscribe.core import proc
from gitscribe.validation.analysis.models import ProcessResult, ScannerCommand


class ScannerExecutionError(RuntimeError):
    """Raised only for infrastructure failures the runner itself can't
    recover from (binary not found, hung process that had to be killed
    after its timeout). A scanner reporting real findings via a non-zero
    exit code is NOT an error - interpreting a scanner's own exit-code
    conventions is each Scanner adapter's job in .parse(), not the
    runner's. The runner only reports what happened; it never decides
    what a given exit code means for a specific tool.
    """


def run_scanner_command(
    command: ScannerCommand,
    telemetry: list[dict] | None = None,
) -> ProcessResult:
    """Scanner-specific policy on top of `core.proc.run`: scrubbed environment
    (PATH + the command's own env), timeout with whole-tree termination, an
    output cap enforced while reading, and diagnostics for every adapter."""
    if command.network_required:
        # security.md 3.9 / 7: with egress off a scanner that needs the network does not run
        # (reported as a failed job, never a clean pass); otherwise the call is in the ledger.
        from gitscribe.core import egress_gateway

        tool = command.args[0].replace("\\", "/").rsplit("/", 1)[-1]
        if egress_gateway.is_offline():
            raise ScannerExecutionError(
                f"{tool} was not run: it needs network access and egress is offline "
                f"({egress_gateway.OFFLINE_ENV} / egress.offline)"
            )
        egress_gateway.record("scanner", tool, 0, detail="network_required")

    env = {**proc.base_env(), **command.env}
    result = proc.run(
        command.args,
        cwd=command.cwd,
        env=env,
        timeout=command.timeout_seconds,
        max_output=command.max_output_bytes,
    )

    if result.status == "not_found":
        raise ScannerExecutionError(f"required scanner not found: {command.args[0]}")

    timed_out = result.status == "timeout"

    if telemetry is not None:
        telemetry.append(
            {
                "scanner_args": command.args,
                "returncode": result.returncode,
                "timed_out": timed_out,
                "truncated": result.truncated,
                "duration_seconds": result.duration_s,
            }
        )

    if timed_out:
        raise ScannerExecutionError(
            f"{command.args[0]} did not finish within {command.timeout_seconds}s"
        )

    return ProcessResult(
        args=command.args,
        returncode=result.returncode,
        stdout=result.stdout,
        stderr=result.stderr,
        timed_out=False,
        truncated=result.truncated,
        duration_seconds=result.duration_s,
    )
