"""`gitscribe config`: inspect and change settings without hand-editing YAML.

    gitscribe config list [--json] [--section index] [--changed]
    gitscribe config get KEY [--json]
    gitscribe config set KEY VALUE        (writes the user-level file)
    gitscribe config unset KEY
    gitscribe config explain KEY
    gitscribe config validate [--json]
    gitscribe config path

Every value shows where it comes from (default / user / repo). `set` and `unset`
only touch the user-level file; a repo's config.yaml is edited by hand so its
comments survive. Keys that only user-level config may set (config_trust) are
honoured only from there. Heavy imports (pydantic schema) are lazy.
"""

from __future__ import annotations

import json
from typing import Any

import typer

from gitscribe.exit_codes import ExitCode

config_app = typer.Typer(help="Inspect and change GitScribe settings.", no_args_is_help=True)


def _fail(message: str, code: ExitCode = ExitCode.USAGE) -> typer.Exit:
    typer.echo(message, err=True)
    return typer.Exit(int(code))


def _load():
    """(repo_path, repo_raw, repo_clean, trust, user_raw) for the current directory."""
    import yaml

    from gitscribe.config_locator import find_config_path
    from gitscribe.core import config_trust, config_view

    repo_path = find_config_path()
    try:
        with open(repo_path) as handle:
            repo_raw = yaml.safe_load(handle) or {}
    except FileNotFoundError:
        repo_raw = {}
    except (OSError, yaml.YAMLError) as exc:
        raise _fail(f"cannot read {repo_path}: {exc}", ExitCode.FAILURE) from exc
    trusted = config_trust.is_trusted_source(repo_path)
    repo_clean = repo_raw if trusted else config_trust.strip_user_only(repo_raw)[0]
    trust = config_trust.apply_trust(repo_raw, repo_path)
    return repo_path, repo_raw, repo_clean, trust, config_view.read_user()


def _validated(raw: dict) -> tuple[dict | None, list[str]]:
    """(full config with defaults, error lines)."""
    from pydantic import ValidationError

    from gitscribe.core.config_schema import GitScribeConfig

    try:
        return GitScribeConfig(**raw).model_dump(), []
    except ValidationError as exc:
        return None, [f"{'.'.join(str(p) for p in e['loc'])}: {e['msg']}" for e in exc.errors()]
    except TypeError as exc:
        return None, [str(exc)]


def _show(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _rows(full: dict, repo_clean: dict, user: dict) -> list[dict]:
    from gitscribe.core import config_trust, config_view

    sources = config_view.classify(full, repo_clean, user)
    rows = []
    for key, leaf in config_view.field_map().items():
        rows.append(
            {
                "key": key,
                "value": config_view.get_path(full, key, leaf.default),
                "source": sources.get(key, "default"),
                "default": leaf.default,
                "type": leaf.type_name,
                "description": leaf.description,
                "user_only": config_trust.is_user_only(key),
            }
        )
    return rows


@config_app.command("list")
def list_cmd(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output."),
    section: str = typer.Option("", "--section", "-s", help="Only keys under this prefix, e.g. `index`."),
    changed: bool = typer.Option(False, "--changed", help="Only values not at their default."),
):
    """List every setting with its value and where it comes from."""
    repo_path, _raw, repo_clean, trust, user = _load()
    full, errors = _validated(trust.raw)
    if full is None:
        raise _fail("config is invalid:\n  " + "\n  ".join(errors), ExitCode.FAILURE)
    rows = [
        r for r in _rows(full, repo_clean, user)
        if (not section or r["key"] == section or r["key"].startswith(section + "."))
        and (not changed or r["source"] != "default")
    ]
    if json_output:
        typer.echo(json.dumps(
            {"schema": 1, "keys": rows, "ignored_repo_keys": list(trust.ignored),
             "paths": {"repo": str(repo_path), "user": str(_user_path())}},
            indent=2, default=str,
        ))
        return
    width = max((len(r["key"]) for r in rows), default=0)
    for r in rows:
        mark = " (user-level only)" if r["user_only"] else ""
        typer.echo(f"{r['key']:<{width}} = {_show(r['value'])}  [{r['source']}]{mark}")
    for warning in trust.warnings:
        typer.echo(f"warning: {warning}", err=True)


def _user_path():
    from gitscribe.core import config_view

    return config_view.user_file()


def _leaf(key: str):
    from gitscribe.core import config_view

    leaves = config_view.field_map()
    if key not in leaves:
        hint = config_view.suggest(key, leaves)
        extra = f" Did you mean: {', '.join(hint)}?" if hint else " Run `gitscribe config list`."
        raise _fail(f"unknown setting {key!r}.{extra}")
    return leaves[key]


@config_app.command("get")
def get_cmd(key: str, json_output: bool = typer.Option(False, "--json")):
    """Print one setting's value."""
    _leaf(key)
    _repo_path, _raw, repo_clean, trust, user = _load()
    full, errors = _validated(trust.raw)
    if full is None:
        raise _fail("config is invalid:\n  " + "\n  ".join(errors), ExitCode.FAILURE)
    row = next(r for r in _rows(full, repo_clean, user) if r["key"] == key)
    typer.echo(json.dumps({"key": key, "value": row["value"], "source": row["source"]}, default=str)
               if json_output else _show(row["value"]))


@config_app.command("set", context_settings={"ignore_unknown_options": True})
def set_cmd(key: str, value: str):
    """Set KEY to VALUE in your user-level config (YAML syntax: true, 12, [a, b], or a,b for lists)."""
    from gitscribe.core import config_trust, config_view

    leaf = _leaf(key)
    _repo_path, _raw, repo_clean, _trust, user = _load()
    parsed = config_view.parse_value(value, leaf)
    new_user = config_view.set_path(user, key, parsed)
    _full, errors = _validated(config_trust.deep_merge(new_user, repo_clean))
    if errors:
        raise _fail(f"{key} = {value!r} is not valid:\n  " + "\n  ".join(errors))
    path = config_view.write_user(new_user)
    typer.echo(f"set {key} = {_show(parsed)}  ({path})")
    if key in config_view.flatten(repo_clean):
        typer.echo(
            f"warning: this repo's config.yaml also sets {key} and takes precedence over your user-level value.",
            err=True,
        )


@config_app.command("unset")
def unset_cmd(key: str):
    """Remove KEY from your user-level config (it falls back to the repo value or the default)."""
    from gitscribe.core import config_view

    _leaf(key)
    new_user, removed = config_view.unset_path(config_view.read_user(), key)
    if not removed:
        typer.echo(f"{key} is not set in your user-level config")
        return
    path = config_view.write_user(new_user)
    typer.echo(f"unset {key}  ({path})")


@config_app.command("explain")
def explain_cmd(key: str):
    """Describe a setting: meaning, type, default, current value, who may set it."""
    leaf = _leaf(key)
    _repo_path, _raw, repo_clean, trust, user = _load()
    full, _errors = _validated(trust.raw)
    row = next((r for r in _rows(full, repo_clean, user) if r["key"] == key), None) if full else None
    typer.echo(f"{key}  ({leaf.type_name})")
    typer.echo(f"  {leaf.description or 'no description'}")
    typer.echo(f"  default: {_show(leaf.default)}")
    if row:
        typer.echo(f"  current: {_show(row['value'])}  [{row['source']}]")
        typer.echo("  who can set it: " + ("user-level config only" if row["user_only"] else "user-level or this repo's config.yaml"))
    typer.echo(f"  change it: gitscribe config set {key} <value>")


@config_app.command("validate")
def validate_cmd(json_output: bool = typer.Option(False, "--json")):
    """Check the effective config against the schema and report unknown keys."""
    from gitscribe.core import config_view

    _repo_path, repo_raw, _clean, trust, user = _load()
    leaves = config_view.field_map()

    def unknown(raw: dict) -> list[str]:
        return sorted(
            k for k in config_view.flatten(raw)
            if k not in leaves and not any(k.startswith(known + ".") for known in leaves)
        )

    _full, errors = _validated(trust.raw)
    report = {
        "valid": not errors,
        "errors": errors,
        "unknown_keys": {"repo": unknown(repo_raw), "user": unknown(user)},
        "ignored_repo_keys": list(trust.ignored),
    }
    if json_output:
        typer.echo(json.dumps(report, indent=2))
    else:
        typer.echo("config is valid" if not errors else "config is invalid:\n  " + "\n  ".join(errors))
        for where, keys in report["unknown_keys"].items():
            if keys:
                typer.echo(f"warning: unknown key(s) in {where} config: {', '.join(keys)}", err=True)
        for warning in trust.warnings:
            typer.echo(f"warning: {warning}", err=True)
    if errors:
        raise typer.Exit(int(ExitCode.FAILURE))


@config_app.command("path")
def path_cmd():
    """Show which files are read."""
    repo_path, _raw, _clean, _trust, _user = _load()
    typer.echo(f"repo:  {repo_path}")
    typer.echo(f"user:  {_user_path()}")
