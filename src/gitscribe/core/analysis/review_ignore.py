"""`review.ignore` (Batch C): user-configurable exclusions for `lint` and `review`.

- `paths`: files (prefix or glob, `*` crosses `/`) left out of the agentic
  review and of non-security lint results.
- `rules`: ruff rule codes or prefixes dropped from lint results.

Security findings (ruff `S*`, the bandit set) can never be hidden here: an `S`
rule in `rules` is dropped with a warning, and `paths` does not hide them.
Suppress an individual finding with `# noqa: S###` at its line (or ruff's own
`per-file-ignores`) so the exception stays visible in code review.
`verify` has its own pipeline and is not affected.
"""

from __future__ import annotations

from gitscribe.core.indexer.scope import matches_pattern, normalize, relative_posix

PROTECTED_PREFIXES = ("S",)


def split_rules(rules: list[str] | None) -> tuple[list[str], list[str]]:
    """(accepted, rejected). Rejected = rules that would silence security checks."""
    accepted, rejected = [], []
    for rule in rules or []:
        code = rule.strip().upper()
        if not code:
            continue
        (rejected if code.startswith(PROTECTED_PREFIXES) else accepted).append(code)
    return accepted, rejected


def path_ignored(file: str, patterns: list[str] | None, repo_root: str = ".") -> bool:
    cleaned = [p for p in (normalize(x) for x in patterns or []) if p]
    if not cleaned:
        return False
    rel = relative_posix(file, repo_root) if file.startswith(("/",)) or ":" in file[:3] else normalize(file)
    return any(matches_pattern(rel, p) for p in cleaned)


def filter_findings(findings: list, ignore: dict | None, repo_root: str = ".") -> tuple[list, int, list[str]]:
    """(kept, ignored_count, warnings) for LintFinding-like objects (`.file`, `.code`)."""
    ignore = ignore or {}
    rules, rejected = split_rules(ignore.get("rules"))
    warnings = []
    if rejected:
        warnings.append(
            f"review.ignore.rules: security rule(s) {', '.join(rejected)} cannot be ignored here; "
            "use `# noqa: <rule>` on the line instead"
        )
    patterns = ignore.get("paths") or []
    kept = []
    for finding in findings:
        code = (finding.code or "").upper()
        if code.startswith(PROTECTED_PREFIXES):
            kept.append(finding)  # security findings are never hidden
            continue
        if path_ignored(finding.file, patterns, repo_root):
            continue
        if rules and code.startswith(tuple(rules)):
            continue
        kept.append(finding)
    return kept, len(findings) - len(kept), warnings


def filter_diff_files(per_file: dict[str, str], ignore: dict | None) -> dict[str, str]:
    patterns = (ignore or {}).get("paths") or []
    if not patterns:
        return per_file
    return {f: d for f, d in per_file.items() if not path_ignored(f, patterns)}
