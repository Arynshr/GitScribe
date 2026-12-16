"""`gitscribe doctor`: what is set up, what is optional, what is missing.

Read-only. Never prints key values, never makes a network call, never loads a model.
A scanner or feature that is not available is reported as such ("did-not-run" semantics), not as
a clean result.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path

from gitscribe import init_profiles

HOOKS = ("pre-push", "pre-merge-commit", "post-merge", "commit-msg")
SCANNERS = ("ruff", "semgrep", "osv-scanner", "betterleaks")


@dataclass
class Check:
    name: str
    status: str  # ok | warn | off
    detail: str
    hint: str = ""

    def as_dict(self) -> dict:
        return asdict(self)


def _hook_checks(root: Path) -> list[Check]:
    hooks_dir = root / ".git" / "hooks"
    if not hooks_dir.is_dir():
        return [Check("git repo", "warn", "no .git/hooks here", "run from a git repo root")]
    out = [Check("git repo", "ok", str(root.resolve()))]
    present = []
    for name in HOOKS:
        path = hooks_dir / name
        if path.is_file() and "gitscribe" in path.read_text(errors="ignore").lower():
            present.append(name)
    if len(present) == len(HOOKS):
        out.append(Check("hooks", "ok", "all 4 installed"))
    elif present:
        out.append(Check("hooks", "warn", f"{len(present)}/4 installed ({', '.join(present)})",
                         "gitscribe init --features hooks --force"))
    else:
        out.append(Check("hooks", "off", "not installed (optional)", "gitscribe init --features hooks"))
    return out


def _index_check() -> list[Check]:
    from gitscribe.core.indexer import index_store

    if not index_store.INDEX_DB_PATH.exists():
        return [Check("index", "off", "not built", "gitscribe index")]
    try:
        cov = index_store.coverage()
        stats = index_store.resolution_stats()
    except Exception as exc:  # a broken or newer index must not break doctor
        return [Check("index", "warn", f"unreadable: {type(exc).__name__}", "gitscribe index --force")]
    if not stats["call_edges"]:
        return [Check("index", "warn", "empty", "gitscribe index")]
    rate = stats["resolution_rate"]
    detail = f"{stats['call_edges']} call edges, {rate:.0%} resolved, {stats['file_dependencies']} file imports"
    if cov.is_partial:
        return [Check("index", "warn", detail + " (PARTIAL: " + "; ".join(cov.partial_reasons) + ")",
                      "raise the index limits, then gitscribe index --force")]
    return [Check("index", "ok", detail)]


def run_checks(root: str = ".", api_key_present: bool = False) -> list[Check]:
    checks = _hook_checks(Path(root))
    checks += _index_check()
    if init_profiles.embeddings_available():
        checks.append(Check("embeddings", "ok", "local extra installed"))
    else:
        checks.append(Check("embeddings", "off", "extra not installed: search is lexical (works, less semantic)",
                            init_profiles.EMBEDDINGS_EXTRA_CMD))
    checks.append(
        Check("LLM key", "ok", "set") if api_key_present
        else Check("LLM key", "off", "not set: deterministic features only", "export API_KEY=<key> or gitscribe init --features llm")
    )
    from gitscribe.core import tools

    for tool in SCANNERS:
        try:
            r = tools.resolve(tool, check_version=False)
        except tools.ToolError as exc:  # a corrupt user lock must not break doctor
            checks.append(Check(f"scanner:{tool}", "warn", str(exc)))
            continue
        label = f"{r.path} ({r.source}{', pinned ' + r.pinned_version if r.pinned_version else ''})"
        if r.usable:
            checks.append(Check(f"scanner:{tool}", "ok" if r.status == "ok" else "warn", label,
                                f"differs from the pinned {r.pinned_version}" if r.status == "differs-from-pin" else ""))
        elif r.source == "tampered" or r.status == "below-minimum":
            checks.append(Check(f"scanner:{tool}", "warn", r.reason or r.status, "gitscribe tools verify"))
        else:
            checks.append(Check(f"scanner:{tool}", "off", "not available: reported as did-not-run, never as clean",
                                tools.KNOWN_TOOLS[tool]["hint"]))
    return checks
