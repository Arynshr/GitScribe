"""`gitscribe init` profiles: choose what gets set up, nothing more.

Pure helpers (no I/O besides checking whether optional packages import-resolve); the CLI does
the work. Init never installs packages and never edits `config.yaml`: optional extras are
reported with the exact command to run, so the core install stays light and opt-in.
"""

from __future__ import annotations

from importlib.util import find_spec

FEATURES: dict[str, str] = {
    "hooks": "git hooks: pre-push, pre-merge-commit, post-merge, commit-msg (fail-open, existing hooks kept as .bak)",
    "alias": "`git merge-preview <branch>` alias",
    "llm": "API key for LLM features (PR text, commit messages, agentic review); stored in .env, mode 600",
    "index": "build the local code index now (symbols, call graph, file imports)",
    "embeddings": "check the optional local-embeddings extra (semantic search); never installed for you",
}

PROFILES: dict[str, tuple[str, ...]] = {
    # local code intelligence only: no hooks, no key, no network
    "minimal": ("index",),
    # the long-standing default
    "standard": ("hooks", "alias", "llm"),
    "full": ("hooks", "alias", "llm", "index", "embeddings"),
}
DEFAULT_PROFILE = "standard"

EMBEDDINGS_EXTRA_CMD = "pip install 'gitscribe[local-embeddings]'"


class InitSelectionError(ValueError):
    """Unknown profile or feature name."""


def resolve_features(profile: str | None, features: str | None) -> list[str]:
    """`--features` (comma separated) wins over `--profile`. Order follows FEATURES."""
    if features:
        wanted = [f.strip().lower() for f in features.split(",") if f.strip()]
        unknown = [f for f in wanted if f not in FEATURES]
        if unknown:
            raise InitSelectionError(
                f"unknown feature(s): {', '.join(unknown)}. Choose from: {', '.join(FEATURES)}"
            )
        chosen = set(wanted)
    else:
        name = (profile or DEFAULT_PROFILE).lower()
        if name not in PROFILES:
            raise InitSelectionError(f"unknown profile '{name}'. Choose from: {', '.join(PROFILES)}")
        chosen = set(PROFILES[name])
    return [f for f in FEATURES if f in chosen]


def embeddings_available() -> bool:
    return all(find_spec(m) is not None for m in ("onnxruntime", "tokenizers", "numpy"))


def needs_git_repo(features: list[str]) -> bool:
    return any(f in features for f in ("hooks", "alias"))


def plan_lines(features: list[str]) -> list[str]:
    lines = ["Will set up:" if features else "Nothing selected."]
    lines += [f"  + {f}: {FEATURES[f]}" for f in features]
    skipped = [f for f in FEATURES if f not in features]
    if skipped:
        lines.append("Skipped (enable with --features): " + ", ".join(skipped))
    return lines
