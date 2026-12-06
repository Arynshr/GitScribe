# Exit codes (frozen at current behaviour; `gitscribe.exit_codes.ExitCode`)
| Code | Name | Meaning |
|---|---|---|
| 0 | OK | success / gate passed |
| 1 | FAILURE | command failed, or a configured policy verdict blocks |
| 2 | USAGE | bad arguments, missing paths, external tool errors (e.g. ruff failure) |
Hooks: exit 124/126/127/129/13x/14x from the hook's inner run (timeout, not found, killed) are treated as infrastructure errors → warning + exit 0. Any other non-zero from the tool blocks.
Known gap: infrastructure errors that exit 1 are still indistinguishable from policy blocks. Splitting them (new code, e.g. 10 = policy block) is a contract change for P3 freeze review; not done here.
