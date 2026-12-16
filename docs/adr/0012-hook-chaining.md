# 0012 — Chaining into hooks GitScribe did not create (H13, security R5)

Status: proposed · Phase: P3 · Touches: `validation/hook.py`, `gitscribe init`

## Context
The installer refused to touch a pre-existing hook it did not create, so a team with its own `pre-push` could not use
GitScribe's gates; `init` skipped it with a warning.

## Decision
A foreign hook is never overwritten and its body is never edited. A delimited, versioned block is inserted right after
its shebang and removed exactly by uninstall (byte-identical to the original). The block runs first and is bounded and
fail-open like the generated hooks: only exit 10 (a configured policy block) blocks; any other failure or a
`GITSCRIBE_HOOK_TIMEOUT` expiry warns and continues. For `pre-push` the ref list on stdin is saved, given to GitScribe
and restored for the foreign hook. A copy of the original is kept once as `<hook>.pre-gitscribe`. Only POSIX-shell hooks
(`sh`, `bash`, `dash`, `zsh`, `ksh`, or no shebang) can be chained; any other language is refused with an explanation.
`install_*_hook(chain=False)` keeps the old refusal. `init` chains all four hooks the same way.

## Consequences
Each command in the block has its own time bound, so worst case is the sum (pre-push runs two). A foreign hook that
`exit`s early still runs after GitScribe, never instead of it. The version marker is shared with generated hooks.

## Reversal condition
If a real-world hook shape (for example `exec` of another program at the top, or CRLF line endings) defeats the block,
refuse that shape explicitly rather than editing the foreign hook further.
