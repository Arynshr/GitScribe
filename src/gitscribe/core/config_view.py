"""Backing logic for `gitscribe config` (Batch C). Pure functions over dicts,
except `field_map()` which reads the pydantic schema (imported lazily).

Where a value comes from: `repo` (repo config.yaml, after the trust filter),
`user` (user-level file), else `default`. Writes always go to the user-level
file: it is the only file GitScribe owns, so rewriting it cannot destroy a
repo's commented config.yaml. Edit a repo's config.yaml by hand.
"""

from __future__ import annotations

import copy
import difflib
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from gitscribe.core import config_trust

HEADER = (
    "# Managed by `gitscribe config`. Comments are not preserved; edit freely.\n"
    "# User-level config: see docs/contracts/user-config.example.yaml\n"
)


@dataclass(frozen=True)
class Leaf:
    key: str
    type_name: str
    default: Any
    description: str
    is_list: bool = False


# --- schema -------------------------------------------------------------------


def _model_of(annotation: Any):
    from pydantic import BaseModel

    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    for arg in getattr(annotation, "__args__", ()) or ():
        if isinstance(arg, type) and issubclass(arg, BaseModel):
            return arg
    return None


def _type_name(annotation: Any) -> str:
    name = getattr(annotation, "__name__", None)
    if name and not getattr(annotation, "__args__", None):
        return name
    return str(annotation).replace("typing.", "").replace("NoneType", "None")


def _is_list(annotation: Any) -> bool:
    import typing

    candidates = [annotation, *(getattr(annotation, "__args__", ()) or ())]
    return any(typing.get_origin(c) is list or c is list for c in candidates)


def field_map() -> dict[str, Leaf]:
    """Dotted key -> Leaf for every settable value in GitScribeConfig."""
    from gitscribe.core.config_schema import GitScribeConfig

    leaves: dict[str, Leaf] = {}

    def walk(model: Any, prefix: str) -> None:
        for name, field in model.model_fields.items():
            key = prefix + name
            sub = _model_of(field.annotation)
            if sub is not None:
                walk(sub, key + ".")
                continue
            leaves[key] = Leaf(
                key=key,
                type_name=_type_name(field.annotation),
                default=field.get_default(call_default_factory=True),
                description=(field.description or "").strip(),
                is_list=_is_list(field.annotation),
            )

    walk(GitScribeConfig, "")
    return leaves


def suggest(key: str, known: dict[str, Leaf] | list[str]) -> list[str]:
    return difflib.get_close_matches(key, list(known), n=3, cutoff=0.5)


# --- dict helpers ---------------------------------------------------------------


def flatten(data: dict, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in (data or {}).items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict) and value:
            out.update(flatten(value, dotted + "."))
        else:
            out[dotted] = value
    return out


def get_path(data: dict, dotted: str, default: Any = None) -> Any:
    node: Any = data
    for part in dotted.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def set_path(data: dict, dotted: str, value: Any) -> dict:
    out = copy.deepcopy(data)
    node = out
    parts = dotted.split(".")
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            node[part] = {}
        node = node[part]
    node[parts[-1]] = value
    return out


def unset_path(data: dict, dotted: str) -> tuple[dict, bool]:
    out = copy.deepcopy(data)
    parents: list[tuple[dict, str]] = []
    node = out
    parts = dotted.split(".")
    for part in parts[:-1]:
        if not isinstance(node.get(part), dict):
            return out, False
        parents.append((node, part))
        node = node[part]
    if parts[-1] not in node:
        return out, False
    del node[parts[-1]]
    for parent, name in reversed(parents):  # prune sections left empty
        if parent[name] == {}:
            del parent[name]
    return out, True


def parse_value(text: str, leaf: Leaf) -> Any:
    """YAML scalar/flow syntax (`true`, `12`, `[a, b]`, `null`); for list settings a
    plain `a,b` is split on commas."""
    import yaml

    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        value = text
    if leaf.is_list and not isinstance(value, list):
        value = [] if value is None else [part.strip() for part in str(text).split(",") if part.strip()]
    return value


# --- sources --------------------------------------------------------------------


def classify(effective: dict, repo_clean: dict, user: dict) -> dict[str, str]:
    """Dotted key -> "repo" | "user" | "default" for every key in `effective`."""
    repo_keys, user_keys = set(flatten(repo_clean)), set(flatten(user))
    return {
        key: "repo" if key in repo_keys else "user" if key in user_keys else "default"
        for key in flatten(effective)
    }


# --- files ----------------------------------------------------------------------


def user_file() -> Path:
    override = os.environ.get(config_trust.USER_CONFIG_ENV)
    return Path(override).expanduser() if override else config_trust.user_config_dir() / "config.yaml"


def read_user() -> dict:
    path = user_file()
    return config_trust._read_yaml(path) if path.is_file() else {}


def write_user(data: dict) -> Path:
    import yaml

    path = user_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".config.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(HEADER)
            yaml.safe_dump(data, handle, sort_keys=False, default_flow_style=False)
        if os.name == "posix":
            os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return path
