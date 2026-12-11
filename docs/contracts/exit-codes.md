# Exit codes (`gitscribe.exit_codes.ExitCode`)
| Code | Name | Meaning |
|---|---|---|
| 0 | OK | success / gate passed |
| 1 | FAILURE | command failed: bad state, crash, bad config, missing tool (infrastructure) |
| 2 | USAGE | bad arguments, missing paths, external tool errors (e.g. ruff failure) |
| 10 | POLICY_BLOCK | a configured policy verdict blocks: `verify` gate FAIL, `hooks.pre_push` / `hooks.merge_check` `block_on_risk`, non-conventional commit message (`commit-msg`) |

Values 0, 1, 2 never change meaning. 10 never collides with the shell/signal codes hooks treat specially (124, 126, 127, 129, 13x, 14x).

**Hooks** (`security.md` section 9): only exit 10 from the inner run blocks. Every other non-zero exit (timeout, killed, not found, crash, bad config, exit 1 or 2) prints a warning and exits 0.

**Contract change (Batch B):** `gitscribe verify` previously exited 1 on a failed gate; it now exits 10. CI scripts that tested for exactly 1 must test for non-zero or 10. `gitscribe lint --fails-on-error` keeps exit 1 (it is not a gate). A `verify` run that crashes before producing a verdict still exits 1.
**Hook upgrade:** hooks installed at version 3 are patched in place by `gitscribe verify --install-hook` (foreign content preserved); `gitscribe init --force` replaces them.
