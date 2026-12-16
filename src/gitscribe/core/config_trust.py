"""Config trust levels (security.md section 5, ADR 0006).

The analyzed repository is hostile data. A committed `config.yaml` may tune
behaviour (thresholds, ignore globs, enabled checks) but must never decide
where code is sent, what gets executed, or what leaves the machine. Those keys
(`USER_ONLY_KEYS`) are honoured only from user-level configuration.

Sources, most to least trusted:
1. `GITSCRIBE_CONFIG` - an explicit file chosen by the user; trusted fully
   and used as the only config file (pre-existing behaviour).
2. User-level file: `<user config dir>/gitscribe/config.yaml`.
3. Repo-level `config.yaml` - user-only keys are stripped with a warning.

`GITSCRIBE_TRUST_REPO_CONFIG=1` (environment = user-level) opts a repo you
trust back into the old behaviour. Pure functions; PyYAML is imported lazily.
"""

from __future__ import annotations

import copy
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

USER_CONFIG_ENV = "GITSCRIBE_CONFIG"
TRUST_REPO_ENV = "GITSCRIBE_TRUST_REPO_CONFIG"

# Dotted paths only user-level config may set. An entry without a deeper path
# that names a mapping (e.g. "egress") covers the whole subtree.
USER_ONLY_KEYS: tuple[str, ...] = (
    "llm.provider",
    "llm.base_url",
    "embedding.provider",
    "validation.ai.provider",
    "validation.ai.base_url",
    "validation.ai.api_key_env",
    "validation.deterministic.betterleaks_live_validation",
    "hooks.post_merge.auto_tag",
    "hooks.post_merge.push_tag",
    "egress",
    "diagnostics",
    "tools",
)

SEMGREP_KEY = "validation.deterministic.semgrep_config"
_REGISTRY_REF = re.compile(r"^(?:p|r|s|auto)(?:/|$)", re.I)


@dataclass(frozen=True)
class TrustResult:
    raw: dict
    ignored: tuple[str, ...] = ()
    user_path: Path | None = None
    warnings: tuple[str, ...] = field(default=())


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


def user_config_dir() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(base) / "gitscribe"


def user_config_path() -> Path | None:
    """The user-level config file if one exists, else None."""
    override = os.environ.get(USER_CONFIG_ENV)
    candidate = Path(override).expanduser() if override else user_config_dir() / "config.yaml"
    return candidate if candidate.is_file() else None


def _read_yaml(path: Path) -> dict:
    import yaml

    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path}: top level must be a mapping")
    return data


def deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _pop_path(data: dict, dotted: str) -> bool:
    parts = dotted.split(".")
    node: Any = data
    for part in parts[:-1]:
        node = node.get(part) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            return False
    if isinstance(node, dict) and parts[-1] in node:
        del node[parts[-1]]
        return True
    return False


def _get_path(data: dict, dotted: str) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def is_local_ruleset(value: Any) -> bool:
    """A semgrep config the repo may set: a relative path inside the repo.
    Registry refs (`p/default`, `auto`), URLs, absolute paths and `..` are not."""
    if not isinstance(value, str) or not value.strip():
        return False
    v = value.strip()
    if "://" in v or _REGISTRY_REF.match(v):
        return False
    if v.startswith(("/", "\\", "~")) or re.match(r"^[A-Za-z]:", v):
        return False
    return ".." not in re.split(r"[\\/]", v)


def is_user_only(key: str) -> bool:
    """True if the dotted `key` may only be set from user-level config."""
    return any(key == k or key.startswith(k + ".") for k in USER_ONLY_KEYS)


def strip_user_only(raw: dict) -> tuple[dict, list[str]]:
    """Return (copy of `raw` without user-only keys, dotted keys removed)."""
    clean = copy.deepcopy(raw)
    ignored = [key for key in USER_ONLY_KEYS if _pop_path(clean, key)]
    value = _get_path(clean, SEMGREP_KEY)
    if value is not None and not is_local_ruleset(value):
        _pop_path(clean, SEMGREP_KEY)
        ignored.append(SEMGREP_KEY)
    return clean, ignored


def is_trusted_source(repo_path: str | os.PathLike | None) -> bool:
    """True if `repo_path` is the user's explicit GITSCRIBE_CONFIG file, or the
    user opted this environment into trusting repo config."""
    if _truthy(os.environ.get(TRUST_REPO_ENV)):
        return True
    override = os.environ.get(USER_CONFIG_ENV)
    if override and repo_path is not None:
        try:
            return Path(override).expanduser().resolve() == Path(repo_path).resolve()
        except OSError:
            return False
    return False


def apply_trust(repo_raw: dict, repo_path: str | os.PathLike | None) -> TrustResult:
    """Combine the repo-level mapping with user-level config under the trust table."""
    if not isinstance(repo_raw, dict):  # malformed file: let schema validation report it
        return TrustResult(raw=repo_raw)
    user_path = user_config_path()
    if is_trusted_source(repo_path):
        explicit_only = bool(os.environ.get(USER_CONFIG_ENV)) and not _truthy(
            os.environ.get(TRUST_REPO_ENV)
        )
        if explicit_only:
            return TrustResult(raw=repo_raw, user_path=user_path)
        user_raw = _read_yaml(user_path) if user_path else {}
        return TrustResult(raw=deep_merge(user_raw, repo_raw), user_path=user_path)

    clean, ignored = strip_user_only(repo_raw)
    user_raw = _read_yaml(user_path) if user_path else {}
    merged = deep_merge(user_raw, clean)
    warnings = ()
    if ignored:
        target = user_path or (user_config_dir() / "config.yaml")
        warnings = (
            f"ignored {', '.join(sorted(ignored))} from repo config.yaml: user-level only "
            f"(a cloned repo must not control endpoints, egress or scanners). "
            f"Set them in {target}, or export {TRUST_REPO_ENV}=1 for a repo you trust.",
        )
    return TrustResult(
        raw=merged, ignored=tuple(sorted(ignored)), user_path=user_path, warnings=warnings
    )
