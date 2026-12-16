import json
import os
import shutil
import stat
import sys
from enum import StrEnum
from pathlib import Path

import click
import typer
import yaml
from dotenv import find_dotenv, load_dotenv
from pydantic import ValidationError

from gitscribe import console, init_profiles, ui
from gitscribe.config_locator import find_config_path
from gitscribe.exit_codes import ExitCode
from gitscribe.core import commit_message as cm, hooks as hook_utils, memory, proc
from gitscribe.core.analysis import linter as linter_mod, review_ignore
from gitscribe.core.analysis.diff_symbols import split_diff_by_file
from gitscribe.core.analysis.rag import (
    answer_query,
    retrieve,
    run_batched_agentic_review,
    write_agentic_findings_by_file,
)
from gitscribe.core.config_schema import GitScribeConfig
from gitscribe.core.diff_parser import (
    GitCommandError,
    _run_git,
    diff_parser_node,
    get_commit_messages,
    get_raw_diff,
)
from gitscribe.core.graph import build_graph
from gitscribe.core.indexer import index_store
from gitscribe.core.llm_client import MissingAPIKeyError, is_placeholder_key
from gitscribe.core.progress import phase
from gitscribe.core.merge_preview import WorktreeError, run_merge_preview
from gitscribe.core.state import GitScribeState
from gitscribe.core.summarizer import summarizer_node

load_dotenv(find_dotenv(usecwd=True))

app = typer.Typer(
    help="GitScribe: A stateful AI-powered Git and code intelligence system",
    no_args_is_help=True,
    # default Typer tracebacks print local variables - build_chat_model's
    # `api_key` would be printed in clear text on any crash
    pretty_exceptions_show_locals=False,
)


def _version_callback(value: bool) -> None:
    if value:
        from importlib import metadata

        try:
            typer.echo(f"gitscribe {metadata.version('gitscribe')}")
        except metadata.PackageNotFoundError:
            typer.echo("gitscribe (development install)")
        raise typer.Exit()


@app.callback()
def _main(
    version: bool = typer.Option(False, "--version", callback=_version_callback, is_eager=True, help="Show version and exit"),
) -> None:
    pass

ENV_PATH = Path(".env")
repo_hooks_dir = Path(".git") / "hooks"


class Style(StrEnum):
    default = "default"
    concise = "concise"
    detailed = "detailed"


def load_config(path: str | None = None) -> dict:
    """Load and validate config.yaml, returning a plain dict.

    `path` defaults to `config_locator.find_config_path()` — resolved fresh
    on every call (not baked into the signature) so it always reflects the
    current working directory, not whatever directory the process started
    in. Fails fast with a clear message on bad config. Returns a plain dict
    (already the result of `GitScribeConfig.as_dict()`) — callers should
    use the return value as-is, not call `.as_dict()` on it again.
    """
    explicit = path is not None  # a caller-chosen path is trusted as before
    path = path or find_config_path()

    from gitscribe.core import config_trust  # stdlib-only; keeps the trust table in one place

    try:
        with open(path) as f:
            raw = yaml.safe_load(f) or {}
    except FileNotFoundError as e:
        if explicit or config_trust.user_config_path() is None:
            console.error(f"config file not found: {path}")
            raise typer.Exit(1) from e
        raw = {}  # no repo config, but a user-level config exists

    if not explicit:
        # security.md section 5: repo-level config cannot set endpoints/egress/scanners.
        trust = config_trust.apply_trust(raw, path)
        raw = trust.raw
        for warning in trust.warnings:
            console.warn(warning)

    try:
        validated = GitScribeConfig(**raw)
    except ValidationError as e:
        console.error(f"invalid config.yaml:\n{e}")
        raise typer.Exit(1) from e

    return validated.as_dict()


class _ExternalCommandFailed(Exception):
    def __init__(self, returncode: int) -> None:
        super().__init__(returncode)
        self.returncode = returncode


def current_branch() -> str:
    """Reuses diff_parser's git-command wrapper instead of a second
    unguarded process call - outside a git repo (or with git
    missing) this now raises the same GitCommandError callers already
    catch, instead of an uncaught CalledProcessError traceback."""
    return _run_git(["rev-parse", "--abbrev-ref", "HEAD"]).strip()


def is_gh_authenticated() -> bool:
    return proc.run(["gh", "auth", "status"], timeout=30).ok


def default_branch() -> str | None:
    """Best-effort repo default branch (e.g. 'main'). Returns None if it
    can't be determined (no origin remote, detached HEAD info, etc.) —
    callers treat that as "unknown", not an error.
    """
    result = proc.run(["git", "symbolic-ref", "refs/remotes/origin/HEAD"], timeout=30)
    if not result.ok:
        return None
    return result.stdout.strip().rsplit("/", 1)[-1]


def has_upstream_tracking_branch() -> bool:
    return proc.run(["git", "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}"], timeout=30).ok


def existing_pr_url(branch: str) -> str | None:
    result = proc.run(["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "url"], timeout=60)
    if not result.ok:
        return None
    try:
        prs = json.loads(result.stdout)
    except json.JSONDecodeError:
        return None
    return prs[0]["url"] if prs else None


def require_api_key() -> None:
    """Fail fast with a clear message before invoking the graph, rather than
    letting a missing key surface as an opaque provider auth error mid-run."""
    if not os.environ.get("API_KEY"):
        console.error("API_KEY not set. Run `gitscribe init` or `export API_KEY=<your-key>`.")
        raise typer.Exit(1)

def _install_hooks(force: bool) -> int:
    """Install each hook independently: an existing "pre-push" (e.g. from a prior
    `gitscribe verify --install-hook`) must not prevent the others from being installed.
    Returns how many were installed."""
    hook_names = ["pre-push", "pre-merge-commit", "post-merge", "commit-msg"]
    installed = 0
    for hook_name in hook_names:
        dest = repo_hooks_dir / hook_name  # git requires the extensionless name here
        if dest.exists() and not force:
            if "gitscribe" in dest.read_text(encoding="utf-8", errors="ignore").lower():
                console.info(f"{hook_name}: already a GitScribe hook - left as is")
                continue
            # someone else's hook: keep it byte-for-byte and chain GitScribe in front of it
            from gitscribe.validation.hook import chain_foreign_hook

            try:
                status = chain_foreign_hook(hook_name, ".")
            except RuntimeError as exc:
                console.warn(f"{exc} Re-run with --force to replace it (the old hook is kept as .bak).")
                continue
            console.success(f"{hook_name}: {status}")
            installed += 1
            continue
        src = Path(__file__).parent / "hooks" / f"{hook_name}.sh"
        if not src.exists():
            console.error(f"hook source missing: {src}")
            raise typer.Exit(1)
        if dest.exists() and dest.read_text() != src.read_text():
            shutil.copy2(dest, dest.with_name(f"{hook_name}.bak"))
        dest.write_text(src.read_text())
        if os.name == "posix":
            dest.chmod(dest.stat().st_mode | stat.S_IEXEC)
        installed += 1

    if installed:
        console.success(f"installed {installed} git hook(s) into {repo_hooks_dir}")
    else:
        console.info("all git hooks already present - nothing to install")
    return installed


def _init_build_index() -> bool:
    """Best-effort first index for `init`: a failure here never fails init."""
    try:
        config = load_config()
        with ui.open_run("index", "auto", subtitle="first index") as run:
            result = index_store.reindex(".", config, emitter=run.emitter)
    except typer.Exit:
        console.warn("could not read the config - build the index later with `gitscribe index`")
        return False
    except Exception as exc:  # degrade, don't fail
        console.warn(f"first index failed ({type(exc).__name__}: {exc}) - run `gitscribe index` later")
        return False
    stats = index_store.resolution_stats()
    console.success(
        f"indexed {result.files_changed + result.files_skipped} file(s): {stats['call_edges']} call edges, "
        f"{(stats['resolution_rate'] or 0):.0%} resolved, {stats['file_dependencies']} file imports"
    )
    return True


@app.command()
def init(
    force: bool = typer.Option(False, "--force", help="Replace existing hooks (the old one is kept as <n>.bak)"),
    profile: str = typer.Option(
        init_profiles.DEFAULT_PROFILE, "--profile",
        help="minimal (index only: no hooks, key or network) | standard (hooks + alias + LLM key) | full (adds first index and the embeddings check)",
    ),
    features: str | None = typer.Option(
        None, "--features", help=f"Comma-separated, overrides --profile: {', '.join(init_profiles.FEATURES)}"
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show what would be set up and change nothing"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Never prompt (the API key prompt is skipped)"),
):
    """Set GitScribe up in this repo. Choose what you need: `--profile minimal|standard|full`
    or `--features hooks,index,...`. Nothing is installed or downloaded; `gitscribe doctor` shows status."""
    try:
        selected = init_profiles.resolve_features(profile, features)
    except init_profiles.InitSelectionError as e:
        console.error(str(e))
        raise typer.Exit(2) from e

    if dry_run:
        for line in init_profiles.plan_lines(selected):
            console.info(line)
        return

    if init_profiles.needs_git_repo(selected) and not repo_hooks_dir.exists():
        console.error(".git/hooks not found - run this from a git repo root")
        raise typer.Exit(1)

    if "hooks" in selected:
        _install_hooks(force)
    if "alias" in selected:
        _ensure_merge_preview_alias()
    if "llm" in selected:
        if yes:
            console.info("skipping the API key prompt (--yes); set it with `export API_KEY=<your-key>`")
        else:
            _ensure_api_key()
    indexed = _init_build_index() if "index" in selected else False
    if "embeddings" in selected:
        if init_profiles.embeddings_available():
            console.success("local embeddings extra is installed")
        else:
            console.info(
                "embeddings: extra not installed - search stays lexical. To enable semantic search: "
                + init_profiles.EMBEDDINGS_EXTRA_CMD
            )

    console.info("\nNext:")
    if "index" not in selected or not indexed:
        console.info("  gitscribe index                  build the code graph")
    console.info('  gitscribe query "how does X work"  search the codebase')
    console.info("  gitscribe graph <symbol>           who calls it / what it calls")
    console.info("  gitscribe doctor                   what is set up, what is optional")


@app.command()
def doctor(
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
):
    """Show what is set up and what is optional or missing. Read-only; never prints keys."""
    from gitscribe import doctor as doctor_mod

    load_dotenv(ENV_PATH)
    checks = doctor_mod.run_checks(".", api_key_present=not is_placeholder_key(os.environ.get("API_KEY")))
    if json_output:
        typer.echo(json.dumps([c.as_dict() for c in checks], indent=2))
        return
    marks = {"ok": ("✓", "info"), "warn": ("!", "warning"), "off": ("·", "info")}
    for c in checks:
        mark, severity = marks.get(c.status, ("?", "info"))
        console.line(f"  {mark} {c.name:<18} {c.detail}", severity)
        if c.hint:
            console.line(f"      → {c.hint}", "info")


def _ensure_merge_preview_alias() -> None:
    """Registers `git merge-preview <branch>` as a shortcut for
    `gitscribe merge-preview <branch>`, auto-configured here so users get
    it for free from `gitscribe init` rather than a separate manual step.
    Merge-preview isn't a real git hook (git has no hook that fires on a
    conflict — it skips pre-merge-commit entirely when the merge stops
    short on conflicts), so a git alias is the closest "native-feeling"
    integration point available.
    """
    existing = proc.run(["git", "config", "--get", "alias.merge-preview"], timeout=30)
    if existing.ok and existing.stdout.strip() and "gitscribe merge-preview" not in existing.stdout:
        console.warn(
            f"git alias 'merge-preview' already set to '{existing.stdout.strip()}' - leaving it alone"
        )
        return

    result = proc.run(["git", "config", "alias.merge-preview", "!gitscribe merge-preview"], timeout=30)
    if not result.ok:
        console.warn(f"could not configure `git merge-preview` alias: {result.stderr.strip()}")
        return
    console.success("configured `git merge-preview <branch>` as a shortcut for `gitscribe merge-preview <branch>`")


def _ensure_api_key() -> None:
    """Write API_KEY to .env if not already available"""
    load_dotenv(ENV_PATH)
    if not is_placeholder_key(os.environ.get("API_KEY")):
        console.info(f"{console.PREFIX} API_KEY already set - leaving .env untouched")
        return

    try:
        api_key = typer.prompt("Enter your LLM API key (provider is set in config.yaml)", hide_input=True)
    except (typer.Abort, click.exceptions.Abort):
        # Non-interactive context (CI, script, piped stdin) - the hook is
        # already installed at this point, so don't fail the whole command
        # over an optional convenience step.
        console.warn(
            "no interactive terminal - skipping API key setup. "
            "Set it later with `export API_KEY=<your-key>` or re-run `gitscribe init`."
        )
        return
    if not api_key.strip():
        console.warn("no key entered - skipping .env write")
        return

    existing = ENV_PATH.read_text() if ENV_PATH.exists() else ""
    lines = [ln for ln in existing.splitlines() if ln and not ln.startswith("API_KEY=")]
    lines.append(f"API_KEY={api_key}")
    ENV_PATH.write_text("\n".join(lines) + "\n")
    if os.name == "posix":
        ENV_PATH.chmod(0o600)  # secret: owner-only
    console.success(f"wrote API_KEY to {ENV_PATH.resolve()}")
    # exit code 1 = inside a repo and NOT ignored (128 = not a repo: nothing to warn about)
    if proc.run(["git", "check-ignore", "-q", "--", str(ENV_PATH)], timeout=30).returncode == 1:
        console.warn(f"{ENV_PATH} is not in .gitignore - add it so the API key is never committed")


_PATH_OPT = typer.Option(None, "--path", "-p", help="Limit to these files/folders (repeatable)")
_STREAM_OPT = typer.Option(
    "auto", "--stream",
    help="Progress: auto (live on a TTY), live, json (NDJSON events + final result), off",
)


def _existing_paths(paths: list[str] | None) -> list[str] | None:
    """Fail early on a typo'd --path instead of silently doing nothing."""
    if not paths:
        return None
    missing = [p for p in paths if not Path(p).exists()]
    if missing:
        console.error(f"path not found: {', '.join(missing)}")
        raise typer.Exit(2)
    return list(paths)


def _scope_label(paths: list[str] | None) -> str:
    return " · ".join(paths) if paths else ""


def _invoke_generation(config: dict, branch: str, style: str, paths: list[str] | None, stream: str, title: str):
    """Run the generation graph with phase events. With `paths`, the PR diff
    is limited to those paths up front, so summary, risk, retrieval and
    validation only ever see the selected files."""
    raw_diff = ""
    if paths:
        raw_diff = get_raw_diff(paths=paths)
        if not raw_diff.strip():
            raise GitCommandError(f"no changes under {', '.join(paths)} relative to the base branch")
    subtitle = " · ".join(filter(None, [branch, _scope_label(paths)]))
    with ui.open_run(title, stream, subtitle=subtitle) as run:
        graph = build_graph(config, emitter=run.emitter)
        result = graph.invoke(GitScribeState(
            branch_name=branch, style=style, attempt_count=0, fallback_used=False,
            status="pending", raw_diff=raw_diff,
        ))
    run.result(
        status=result.get("status"), title=result.get("pr_title"), body=result.get("pr_body"),
        validation=result.get("validation_status"), failure=result.get("failure_type"),
    )
    return result


def _show_validation(result: dict) -> None:
    """Surface what validation found when it failed or errored - the graph
    only carries a count/summary, so without this the user can't tell what
    to fix."""
    if result.get("validation_status") not in ("FAIL", "ERROR"):
        return
    console.warn(f"validation {result['validation_status']}: {result.get('validation_summary', '')}")
    colors = {"critical": "error", "high": "error", "error": "error", "medium": "warning"}
    for severity, text in result.get("validation_findings", []):
        console.line(f"  [{severity.upper()}] {text}", colors.get(severity, "info"))
    shown = len(result.get("validation_findings", []))
    total = result.get("validation_findings_count", 0)
    if total > shown:
        console.info(f"  ... {total - shown} more")
    console.info("  full report: gitscribe verify    (skip for one run: --no-validate)")


def _apply_validate_flag(config: dict, validate: bool | None) -> dict:
    """Per-run override of the validation stage inside generation.
    None = follow config.yaml; False = skip validation entirely (no scanners
    run, generation is never gated); True = run it even if config disables it.
    """
    if validate is not None:
        config.setdefault("validation", {})["enabled"] = validate
    return config


@app.command()
def generate(
    dry_run: bool = typer.Option(False, "--dry-run", help="Skip saving to memory; still calls the LLM"),
    style: Style = typer.Option(Style.default, "--style", help="Style preset for the generated description"),
    validate: bool | None = typer.Option(
        None, "--validate/--no-validate",
        help="Run or skip the validation stage for this run (default: follow config.yaml)",
    ),
    path: list[str] | None = _PATH_OPT,
    stream: str = _STREAM_OPT,
):
    """Generate a PR description for the current branch's diff (or only the --path files)."""
    require_api_key()
    config = _apply_validate_flag(load_config(), validate)
    paths = _existing_paths(path)

    try:
        result = _invoke_generation(config, current_branch(), style.value, paths, stream, "generate")
    except GitCommandError as e:
        console.error(str(e))
        raise typer.Exit(1) from e

    console.info(f"\nTitle: {result.get('pr_title')}\n")
    console.info(result.get("pr_body", "(no body generated)"))
    _show_validation(result)

    status = result.get("status")

    if status == "skipped":
        console.warn("skipped: diff below trivial threshold, used template fallback")
        return

    if status == "failed":
        # generator_node/failure_router set these before template_fallback
        # took over; surface them instead of silently reporting success on
        # a generic template - this used to be indistinguishable from a
        # real successful generation.
        reason = result.get("failure_type", "unknown")
        last_error = (result.get("last_error") or "")[:200]
        console.error(
            f"LLM generation failed after {result.get('attempt_count', '?')} attempt(s) "
            f"({reason}: {last_error}) - used a generic template instead."
        )
        if dry_run:
            console.info("\n[dry-run: not saved to memory]")
            return
        memory.save_pr(result["branch_name"], result["pr_title"], result["pr_body"])
        console.warn("saved fallback template to memory (not a real generated description)")
        return

    if dry_run:
        console.info("\n[dry-run: not saved to memory]")
        return

    if status == "success":
        memory.save_pr(result["branch_name"], result["pr_title"], result["pr_body"])
        console.success("saved to memory")


@app.command(name="create-pr")
def create_pr(
    style: Style = typer.Option(Style.default, "--style"),
    push: bool = typer.Option(True, "--push/--no-push", help="Push the branch to origin first if it has no upstream tracking branch"),
    validate: bool | None = typer.Option(
        None, "--validate/--no-validate",
        help="Run or skip the validation stage for this run (default: follow config.yaml)",
    ),
    path: list[str] | None = _PATH_OPT,
    stream: str = _STREAM_OPT,
):
    """Generate a PR description and open the PR via `gh`.

    Handles the common `gh pr create` failure causes proactively instead
    of just reporting them after the fact:
      - branch not pushed to remote -> pushes it (unless --no-push)
      - PR already exists for this branch -> prints its URL and exits, no error
      - on the repo's default branch -> caught early with a clear message
    """
    if not shutil.which("gh"):
        console.error("`gh` CLI not found. Install it: https://cli.github.com")
        raise typer.Exit(1)
    if not is_gh_authenticated():
        console.error("`gh` is not authenticated. Run `gh auth login` first.")
        raise typer.Exit(1)

    try:
        branch = current_branch()
    except GitCommandError as e:
        console.error(str(e))
        raise typer.Exit(1) from e
    base = default_branch()
    if base and branch == base:
        console.error(f"you're on '{branch}', the repo's default branch — checkout a feature branch first.")
        raise typer.Exit(1)

    existing_url = existing_pr_url(branch)
    if existing_url:
        console.info(f"{console.PREFIX} a PR already exists for '{branch}': {existing_url}")
        return

    if not has_upstream_tracking_branch():
        if not push:
            console.error(
                f"'{branch}' has no upstream on origin. "
                f"Push it first (`git push -u origin {branch}`) or re-run without --no-push.",
            )
            raise typer.Exit(1)
        console.info(f"{console.PREFIX} '{branch}' has no upstream — pushing to origin...")
        try:
            # --no-verify: this push is create-pr's own internal step (to
            # satisfy `gh pr create`'s remote-branch requirement), not a
            # user-initiated push. Without --no-verify this re-fires the
            # installed pre-push hook (gitscribe pre-push), which -- on a
            # branch with no upstream -- itself calls `gitscribe create-pr`
            # again, which pushes again, re-firing the hook again: an
            # unbounded recursive loop on the very first push of a new
            # branch. The risk check has already run once for this diff;
            # re-running it on GitScribe's own plumbing push serves no
            # purpose and is the actual cause of the loop.
            pushed = proc.run_inherit(["git", "push", "-u", "origin", "--no-verify", "--", branch])
            if not pushed.ok:
                raise _ExternalCommandFailed(pushed.returncode or 1)
        except _ExternalCommandFailed as e:
            console.error("`git push` failed — see output above.")
            raise typer.Exit(e.returncode) from e

    require_api_key()
    config = _apply_validate_flag(load_config(), validate)
    paths = _existing_paths(path)
    try:
        result = _invoke_generation(config, branch, style.value, paths, stream, "create-pr")
    except GitCommandError as e:
        console.error(str(e))
        raise typer.Exit(1) from e

    _show_validation(result)
    status = result.get("status")
    if status == "failed":
        reason = result.get("failure_type", "unknown")
        last_error = (result.get("last_error") or "")[:200]
        console.error(
            f"LLM generation failed after {result.get('attempt_count', '?')} attempt(s) "
            f"({reason}: {last_error}) - not opening a PR with a generic template. "
            "Check API_KEY / model config / network and retry."
        )
        raise typer.Exit(1)
    if status == "skipped":
        console.warn("diff below trivial threshold - opening PR with a generic template description")

    created = proc.run_inherit(
        ["gh", "pr", "create", "--title", result["pr_title"], "--body", result["pr_body"]]
    )
    if not created.ok:
        console.error(
            "`gh pr create` failed (see gh's output above for the reason). "
            "PR description was generated but not opened."
        )
        raise typer.Exit(created.returncode or 1)

    memory.save_pr(result["branch_name"], result["pr_title"], result["pr_body"])


def _note_index_coverage() -> None:
    """Tell the user when query/graph results come from a partial or scoped
    index. Never fails the command."""
    try:
        cov = index_store.coverage()
    except Exception:
        return
    if cov.is_partial:
        console.warn("index is PARTIAL (" + "; ".join(cov.partial_reasons) + ") - results may miss code outside it.")
    elif cov.is_scoped:
        typer.echo(
            f"index covers only: {', '.join(cov.include) or 'whole repo'}"
            + (f" (excluding {', '.join(cov.exclude)})" if cov.exclude else ""),
            err=True,  # stdout stays clean for --json
        )


@app.command()
def index(
    repo_root: str = typer.Option(".", help="Repo root to index"),
    json_output: bool = typer.Option(False, "--json", help="Machine-readable output"),
    force: bool = typer.Option(False, "--force", help="Bypass hash check, full rebuild"),
    path: list[str] | None = _PATH_OPT,
    stream: str = _STREAM_OPT,
):
    """Build/refresh the code graph + embeddings. Incremental by default
    (Merkle hash skip/reuse) — pass --force for a full rebuild. With --path,
    only those files/folders are (re)indexed and the rest of the index is
    left untouched.
    """
    config = load_config()  # already a dict — see load_config() docstring
    paths = _existing_paths(path)
    with ui.open_run("index", stream, machine=json_output, subtitle=_scope_label(paths)) as run:
        result = index_store.reindex(repo_root, config, force=force, paths=paths, emitter=run.emitter)

    conn = index_store._get_connection()
    symbol_count = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
    edge_count = conn.execute("SELECT COUNT(*) FROM edges").fetchone()[0]
    resolved_count = conn.execute("SELECT COUNT(*) FROM edges WHERE resolved = 1").fetchone()[0]
    conn.close()
    quality = index_store.resolution_stats()

    stats = {
        "symbols": symbol_count,
        "edges": edge_count,
        "resolved_edges": resolved_count,
        "files_changed": result.files_changed,
        "files_skipped": result.files_skipped,
        "skipped_entirely": result.skipped_entirely,
        "partial": result.partial,
        "partial_reasons": result.partial_reasons,
        "files_deferred": result.files_deferred,
        # additive (v3): call-graph quality and file-level imports
        "call_resolution_rate": quality["resolution_rate"],
        "call_edges_by_confidence": quality["by_confidence"],
        "file_dependencies": quality["file_dependencies"],
    }

    run.result(**stats)
    if json_output:
        typer.echo(json.dumps(stats, indent=2))
    elif result.skipped_entirely:
        console.info("index unchanged since last run, nothing to do")
    else:
        console.success(
            f"indexed {symbol_count} symbols, {edge_count} edges ({resolved_count} resolved) "
            f"— {result.files_changed} file(s) reprocessed, {result.files_skipped} skipped"
        )
        by = quality["by_confidence"]
        console.info(
            f"  calls: {by.get('exact', 0)} exact, {by.get('import', 0)} via imports, "
            f"{by.get('heuristic', 0)} guessed (~), {by.get('unresolved', 0)} unresolved "
            f"(external, builtin or ambiguous) · {quality['file_dependencies']} file imports"
        )
        console.info("  next: gitscribe query \"...\" · gitscribe graph <symbol> · gitscribe graph --cycles")
    if result.partial and not json_output:
        console.warn(
            "index is PARTIAL: " + "; ".join(result.partial_reasons)
            + ". Raise the limit(s) in `index:` and run `gitscribe index --force` to complete it."
        )
    if config["diagnostics"]["enabled"]:
        from gitscribe.core import diagnostics

        diagnostics.record(
            "index",
            "success",
            result.duration_s,
            {"files": result.files_changed + result.files_skipped, "symbols": symbol_count},
            config=config["diagnostics"],
        )


@app.command(name="review")
def review_cmd(
    lint_only: bool = typer.Option(False, "--lint-only", help="Static pass only, no LLM cost"),
    as_json: bool = typer.Option(False, "--json", help="Scriptable output"),
    base: str = typer.Option("origin/main", help="Diff base for the agentic pass"),
    head: str = typer.Option("HEAD", help="Diff head for the agentic pass"),
    sandboxed: bool = typer.Option(
        False,
        "--sandboxed",
        help="Route the agentic pass through the local llama.cpp server "
        "(gitscribe.validation's config) instead of the cloud BYOK provider.",
    ),
):
    """Run lint + agentic review, write review_findings, print summary."""
    config = load_config()
    lint_count = 0
    if config.get("review", {}).get("lint", {}).get("enabled", True):
        try:
            findings = _apply_review_ignore(linter_mod.run_ruff("."), config)
            lint_count = linter_mod.write_lint_findings(findings)
        except (linter_mod.RuffNotFoundError, linter_mod.RuffError) as e:
            console.warn(f"lint pass skipped: {e}")
    agentic_count = 0
    if not lint_only and config.get("review", {}).get("agentic", {}).get("enabled", True):
        try:
            raw_diff = get_raw_diff(base=base, head=head)
        except GitCommandError as e:
            console.warn(f"skipping agentic review, couldn't get diff: {e}")
            raw_diff = ""
        if raw_diff.strip():
            # Gate + batch: files with no error-severity lint findings and
            # low blast radius are skipped entirely (lint's bandit-style
            # rules already caught anything dangerous on the current
            # tree); everything else is packed into as few LLM calls as
            # fit the token budget instead of one call per file.
            per_file_diffs = review_ignore.filter_diff_files(
                split_diff_by_file(raw_diff), (config.get("review") or {}).get("ignore")
            )
            try:
                results, anchors, reviewed_files = run_batched_agentic_review(
                    per_file_diffs, config, sandboxed=sandboxed
                )
                agentic_count = write_agentic_findings_by_file(results, anchors)
                skipped = len(per_file_diffs) - len(reviewed_files)
                console.info(
                    f"agentic review: {len(reviewed_files)} file(s) sent to "
                    f"{'the local model' if sandboxed else 'the LLM'}, "
                    f"{skipped} skipped by gate, {agentic_count} finding(s)"
                )
            except Exception as e:
                console.warn(f"agentic review failed: {e}")
        else:
            console.info("empty diff, skipping agentic review (index staleness is a separate condition)")
    if as_json:
        typer.echo(json.dumps({"lint_findings": lint_count, "agentic_findings": agentic_count}))
    else:
        console.success(f"review: {lint_count} lint finding(s), {agentic_count} agentic finding(s)")
        if lint_count:
            console.info("  details: gitscribe lint    (auto-repair: gitscribe lint --fix --format)")

@app.command()
def query(
    text: str = typer.Argument(..., help="Natural language query"),
    top_k: int = typer.Option(5, help="Number of matches"),
    json_output: bool = typer.Option(False, "--json", help="Raw retrieval context as JSON, no LLM call"),
    raw: bool = typer.Option(False, "--raw", help="Print raw retrieved context only, skip LLM synthesis"),
    stream: str = _STREAM_OPT,
):
    """Ask a question about the indexed codebase.

    By default this synthesizes an answer via the configured LLM, grounded
    in retrieved symbols (cited as name/file:line). Use --raw for the
    context-block output only, or --json for structured retrieval data
    with no LLM call (and no cost).
    """
    config = load_config()
    try:
        with ui.open_run("query", stream, machine=json_output or raw, subtitle=text[:60], to_stderr=True) as run:
            with phase(run.emitter, "retrieve") as info:
                context = retrieve(text, config, top_k=top_k)
                info["symbols"] = len(context.snippets)
    except Exception as e:
        console.error(f"retrieval failed: {e}")
        raise typer.Exit(code=1) from e

    _note_index_coverage()

    if not context.snippets:
        console.warn(
            "no relevant symbols found for that query. Run `gitscribe index` first "
            "if you haven't, or try rephrasing."
        )
        raise typer.Exit(code=1)

    if json_output:
        typer.echo(context.model_dump_json(indent=2))
        return

    if raw:
        typer.echo(context.as_prompt_block())
        return

    require_api_key()
    try:
        with ui.open_run("query", stream, subtitle="answer", to_stderr=True) as run:
            with phase(run.emitter, "answer"):
                answer = answer_query(text, context, config)
        typer.echo(answer)
        typer.echo("\n--- context used ---")
        typer.echo(context.as_prompt_block())
    except MissingAPIKeyError as e:
        console.error(str(e))
        raise typer.Exit(code=1) from e
    except Exception as e:
        console.warn(f"answer synthesis failed ({e}); showing raw context instead:")
        typer.echo(context.as_prompt_block())


def _print_lint(findings, paths_label: str) -> None:
    if not findings:
        console.success("no lint findings")
        return
    by_file = linter_mod.findings_by_file(findings)
    for file, items in by_file.items():
        console.line(f"\n{file}", severity="info")
        for f in sorted(items, key=lambda x: (x.lineno, x.col)):
            mark = "  [fixable]" if f.fixable else ""
            console.line(
                f"  {f.lineno}:{f.col:<4} {f.severity:7} {f.code:7} {f.message}{mark}", severity=f.severity
            )
    errors = sum(1 for f in findings if f.severity == "error")
    fixable = sum(1 for f in findings if f.fixable)
    console.info(
        f"\n{len(findings)} finding(s): {errors} error(s), {len(findings) - errors} warning(s); "
        f"severity score {linter_mod.severity_score(findings):.2f}"
    )
    if fixable:
        console.info(f"{fixable} auto-fixable -> gitscribe lint --fix{paths_label}   (preview first: --diff)")


@app.command()
def lint(
    repo_root: str = typer.Option(".", help="Repo root to lint"),
    path: list[str] | None = _PATH_OPT,
    json_output: bool = typer.Option(False, "--json"),
    fails_on_error: bool = typer.Option(True, help="Exit 1 if any error-severity finding exists"),
    fix: bool = typer.Option(False, "--fix", help="Apply ruff's safe auto-fixes, then re-lint"),
    unsafe_fixes: bool = typer.Option(False, "--unsafe-fixes", help="With --fix: also apply fixes ruff marks unsafe"),
    format_code: bool = typer.Option(False, "--format", help="Also run `ruff format`"),
    diff: bool = typer.Option(False, "--diff", help="Preview what --fix/--format would change; modify nothing"),
):
    """List ruff findings (file, line, rule, message); `--fix` / `--format` repair them."""
    paths = _existing_paths(path)
    label = f" --path {' --path '.join(paths)}" if paths else ""
    config = _optional_config()
    try:
        if diff:
            out = linter_mod.preview_fixes(repo_root, paths, unsafe_fixes)
            if format_code:
                out += linter_mod.format_code(repo_root, paths, diff=True)
            console.info(out.strip() or "nothing to change")
            return

        before = _apply_review_ignore(linter_mod.run_ruff(repo_root, paths), config)
        if fix or format_code:
            if fix:
                linter_mod.apply_fixes(repo_root, paths, unsafe_fixes)
            if format_code:
                linter_mod.format_code(repo_root, paths)
        findings = (
            _apply_review_ignore(linter_mod.run_ruff(repo_root, paths), config) if (fix or format_code) else before
        )
    except linter_mod.RuffNotFoundError as e:
        console.error(str(e))
        raise typer.Exit(1) from e
    except linter_mod.RuffError as e:
        console.error(f"ruff failed: {e}")
        raise typer.Exit(2) from e

    if json_output:
        typer.echo(json.dumps([f.model_dump() for f in findings], indent=2))
    else:
        if fix or format_code:
            console.success(f"fixed {max(len(before) - len(findings), 0)} of {len(before)} finding(s); {len(findings)} remain")
        _print_lint(findings, label)

    if fails_on_error and any(f.severity == "error" for f in findings):
        raise typer.Exit(code=1)


def _parse_symbol_spec(spec: str) -> tuple[str | None, str | None, str]:
    """`name` | `Class.name` | `path/to/file.py:name` -> (file_hint, class_hint, name)."""
    file_hint = None
    if ":" in spec:
        file_hint, _, spec = spec.rpartition(":")
    class_hint = None
    if "." in spec:
        class_hint, _, spec = spec.rpartition(".")
    return file_hint or None, class_hint or None, spec


def _find_symbol(conn, symbol: str) -> tuple[int, str]:
    """Resolves a user-typed name to a single (symbol_id, matched_name).
    Accepts `name`, `Class.method` and `path/to/file.py:name`. An exact match wins if
    unambiguous; otherwise falls back to a substring search. Exits via typer.Exit on no-match
    or ambiguous-match, listing the candidates with the exact spelling that selects each one."""
    file_hint, class_hint, name = _parse_symbol_spec(symbol)
    sql = "SELECT id, name, kind, file, lineno, parent FROM symbols WHERE name = ? AND kind != 'import'"
    args: list = [name]
    if class_hint:
        sql += " AND parent = ?"
        args.append(class_hint)
    exact = conn.execute(sql, args).fetchall()
    if file_hint:
        exact = [r for r in exact if r["file"].replace("\\", "/").endswith(file_hint.replace("\\", "/"))]
    if len(exact) == 1:
        return exact[0]["id"], exact[0]["name"]
    if len(exact) > 1:
        console.error(f"ambiguous symbol '{symbol}' - found {len(exact)} times:")
        for r in exact:
            qual = f"{r['parent']}.{r['name']}" if r["parent"] else r["name"]
            console.line(f"  {r['file']}:{r['lineno']}  {r['kind']} {qual}   → gitscribe graph {r['file']}:{qual}")
        raise typer.Exit(code=1)

    fuzzy = conn.execute(
        "SELECT id, name, file FROM symbols WHERE name LIKE ? AND kind != 'import' ORDER BY LENGTH(name) ASC LIMIT 10",
        (f"%{name}%",),
    ).fetchall()
    if not fuzzy:
        console.error(f"no symbol matching '{symbol}' found. Run `gitscribe index` first?")
        raise typer.Exit(code=1)
    if len(fuzzy) > 1:
        console.warn(f"no exact match for '{symbol}'. Closest matches:")
        for r in fuzzy:
            console.line(f"  {r['name']}  ({r['file']})")
        console.info("Re-run with one of the names above.")
        raise typer.Exit(code=1)

    console.warn(f"no exact match for '{symbol}' — using closest match '{fuzzy[0]['name']}'")
    return fuzzy[0]["id"], fuzzy[0]["name"]


def _print_lines(lines) -> None:
    for text, severity in lines:
        console.line(text, severity)


@app.command()
def graph(
    symbol: str | None = typer.Argument(None, help="Symbol: name, Class.method or path/to/file.py:name"),
    depth: int = typer.Option(2, help="Traversal depth"),
    json_output: bool = typer.Option(False, "--json"),
    direction: str = typer.Option("both", "--direction", help="callers | callees | both"),
    min_confidence: str = typer.Option(
        "heuristic", "--min-confidence", help="exact | import | heuristic: hide edges resolved less reliably"
    ),
    tree: bool | None = typer.Option(
        None, "--tree/--flat", help="Tree (default on a terminal) or the flat list (default for --json)"
    ),
    file: str | None = typer.Option(None, "--file", help="File-level import graph for this file"),
    cycles: bool = typer.Option(False, "--cycles", help="List import cycles between files"),
):
    """Call hierarchy and dependency views: who calls a symbol, what it calls, which files import
    a file, and import cycles."""
    from gitscribe import graph_view

    if direction not in ("both", "callers", "callees"):
        console.error("--direction must be callers, callees or both")
        raise typer.Exit(2)
    if min_confidence not in ("exact", "import", "heuristic"):
        console.error("--min-confidence must be exact, import or heuristic")
        raise typer.Exit(2)

    if cycles:
        found = index_store.import_cycles()
        _note_index_coverage()
        if json_output:
            typer.echo(json.dumps(found, indent=2))
        else:
            _print_lines(graph_view.render_cycles(found))
        return

    if file:
        matched = index_store.match_indexed_file(file)
        if matched is None:
            console.error(f"'{file}' is not in the index. Run `gitscribe index` first?")
            raise typer.Exit(1)
        imports = index_store.file_dependencies(matched, depth=depth)
        imported_by = index_store.file_dependents(matched, depth=depth)
        _note_index_coverage()
        if json_output:
            typer.echo(json.dumps({
                "file": matched,
                "imports": [d.model_dump() for d in imports],
                "imported_by": [d.model_dump() for d in imported_by],
            }, indent=2))
        else:
            _print_lines(graph_view.render_files(matched, imports, imported_by))
        return

    if not symbol:
        console.error("give a symbol (name, Class.method, path.py:name), or use --file / --cycles")
        raise typer.Exit(2)

    conn = index_store._get_connection()
    try:
        symbol_id, matched_name = _find_symbol(conn, symbol)
    finally:
        conn.close()

    use_tree = tree if tree is not None else not json_output
    want = {"callers": ("caller",), "callees": ("callee",), "both": ("caller", "callee")}[direction]

    if use_tree:
        trees = {
            d: index_store.call_tree(symbol_id, d, max_depth=depth, min_confidence=min_confidence)
            for d in want
        }
        _note_index_coverage()
        if json_output:
            typer.echo(json.dumps({d: t.model_dump() for d, t in trees.items()}, indent=2))
            return
        for i, d in enumerate(want):
            if i:
                console.info("")
            _print_lines(graph_view.render_tree(trees[d]))
        return

    results = [r for r in index_store.blast_radius(symbol_id, max_depth=depth) if r.direction in want]
    _note_index_coverage()
    if json_output:
        typer.echo(json.dumps([r.model_dump() for r in results], indent=2))
        return

    console.info(f"Blast radius for '{matched_name}' (depth {depth}):")
    for d, heading in (("caller", "Callers (who depends on it)"), ("callee", "Callees (what it depends on)")):
        if d not in want:
            continue
        group = [r for r in results if r.direction == d]
        console.info(f"\n{heading}:")
        if not group:
            console.info("  (none)")
            continue
        for r in group:
            indent = "  " * r.depth
            console.info(f"{indent}└─ {r.name}  ({r.file}:{r.lineno})  [depth {r.depth}]")


def _prepare_message(paths, include_untracked, message, stream, title, to_stderr=False):
    """Shared by `commit-message` and `commit`: collect -> (generate).
    Returns (changes, message, run)."""
    config = load_config()
    if message is None:
        require_api_key()
    subtitle = _scope_label(paths) or "staged changes"
    try:
        with ui.open_run(title, stream, subtitle=subtitle, to_stderr=to_stderr) as run:
            with phase(run.emitter, "collect") as info:
                changes = cm.collect_changes(paths, include_untracked)
                info["files"] = len(changes.files) + len(changes.untracked)
            if changes.empty:
                where = f"under {', '.join(paths)}" if paths else "staged (use --path to pick files)"
                raise cm.CommitMessageError(f"no changes {where}")
            if message is None:
                message = cm.generate_message(changes, config, run.emitter)
    except (GitCommandError, cm.CommitMessageError) as e:
        console.error(str(e))
        raise typer.Exit(1) from e
    return changes, message, run


def _optional_config() -> dict:
    """Config for commands that also work without one (`lint`): {} when neither a
    repo nor a user-level config file exists."""
    from gitscribe.core import config_trust

    if not Path(find_config_path()).is_file() and config_trust.user_config_path() is None:
        return {}
    return load_config()


def _apply_review_ignore(findings: list, config: dict) -> list:
    """Drop findings excluded by `review.ignore` (never security findings)."""
    kept, _, warnings = review_ignore.filter_findings(
        findings, (config.get("review") or {}).get("ignore"), "."
    )
    for warning in warnings:
        console.warn(warning)
    return kept


def _commit_settings() -> dict | None:
    """The `commit_message:` settings, or None (defaults) if config can't load."""
    try:
        return load_config().get("commit_message")
    except (typer.Exit, SystemExit):
        return None


@app.command(name="commit-message")
def commit_message_cmd(
    path: list[str] | None = _PATH_OPT,
    include_untracked: bool = typer.Option(False, "--include-untracked", "-u", help="Also describe new (untracked) files under --path"),
    stream: str = _STREAM_OPT,
):
    """Write a Conventional Commit message for staged changes (or --path). Prints only the message
    on stdout, so it composes: git commit -m "$(gitscribe commit-message)"."""
    _, message, run = _prepare_message(_existing_paths(path), include_untracked, None, stream, "commit-message", to_stderr=True)
    problem = cm.validate_message(message, _commit_settings())
    if problem:
        console.warn(problem)
    run.result(message=message, valid=problem is None)
    if not run.json_stream:
        typer.echo(message)


@app.command()
def commit(
    path: list[str] | None = _PATH_OPT,
    message: str | None = typer.Option(None, "--message", "-m", help="Use this message; no LLM call (manual mode)"),
    include_untracked: bool = typer.Option(False, "--include-untracked", "-u", help="Also add new (untracked) files under --path"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Commit without the confirmation prompt"),
    edit: bool = typer.Option(False, "--edit", "-e", help="Open the message in $EDITOR before committing"),
    dry_run: bool = typer.Option(False, "--dry-run", help="Show the message and what would be committed; commit nothing"),
    no_verify: bool = typer.Option(False, "--no-verify", help="Skip git hooks (including the commit-msg check)"),
    stream: str = _STREAM_OPT,
):
    """Commit staged changes, or only the modified files under --path, with a generated or manual message.

    Only the selected change set is committed; other staged work is left alone.
    """
    paths = _existing_paths(path) if path else None
    changes, message, run = _prepare_message(paths, include_untracked, message, stream, "commit")

    interactive = not yes and not dry_run
    if interactive and (run.json_stream or not sys.stdin.isatty()):
        console.error("non-interactive session: pass --yes to commit (or --dry-run to preview).")
        raise typer.Exit(1)

    while True:
        if edit:
            edited = typer.edit(message)
            message, edit = (edited.strip() if edited else message), False
        problem = cm.validate_message(message, _commit_settings())
        console.info(f"\n{message}\n")
        console.info("  " + ", ".join([*changes.files, *changes.untracked][:8]) + (" …" if len(changes.files) + len(changes.untracked) > 8 else ""))
        if problem:
            console.warn(problem)
        if dry_run:
            return
        if not interactive:
            if problem:
                console.error("refusing to commit an invalid message non-interactively; fix it with -m or --edit.")
                raise typer.Exit(1)
            break
        choice = typer.prompt("commit? [y]es / [e]dit / [n]o", default="y").strip().lower()[:1]
        if choice == "n":
            console.warn("aborted, nothing committed")
            raise typer.Exit(1)
        if choice == "e":
            edit = True
            continue
        if problem:
            console.warn("fix the message first (press e to edit)")
            continue
        break

    try:
        sha = cm.stage_and_commit(message, paths, include_untracked, no_verify)
    except GitCommandError as e:
        console.error(str(e))
        raise typer.Exit(1) from e
    run.result(message=message, commit=sha)
    console.success(f"committed {sha}: {message.splitlines()[0]}")


@app.command(name="pre-push")
def pre_push_cmd():
    cfg = load_config()
    hard_block = cfg.get("hooks", {}).get("pre_push", {}).get("block_on_risk", False)
    try:
        result = hook_utils.get_cached_risk(cfg, base="origin/main", head="HEAD")
    except Exception as e:
        console.warn(f"pre-push risk check skipped ({e})")
        result = None
    threshold = cfg["risk_classifier"]["trivial_threshold"] * 3

    if result and result["risk_score"] >= threshold:
        console.warn(f"high-risk diff ({result['risk_score']:.2f}): {result['risk_reasoning']}")
        if hard_block:
            console.error("blocked — override with: git push --no-verify")
            raise typer.Exit(code=int(ExitCode.POLICY_BLOCK))

    no_upstream = not proc.run(["git", "rev-parse", "-q", "--verify", "@{u}"], timeout=30).ok
    if no_upstream:
        if shutil.which("gitscribe"):
            proc.run_inherit(["gitscribe", "create-pr"])


@app.command(name="merge-check")
def merge_check_cmd():
    cfg = load_config()
    hard_block = cfg.get("hooks", {}).get("merge_check", {}).get("block_on_risk", False)
    try:
        result = hook_utils.get_cached_risk(cfg, base="HEAD", head="MERGE_HEAD")
    except Exception as e:
        console.warn(f"merge-check skipped ({e})")
        return
    threshold = cfg["risk_classifier"]["trivial_threshold"] * 4

    if result["risk_score"] >= threshold:
        console.warn(f"merge risk ({result['risk_score']:.2f}): {result['risk_reasoning']}")
        if hard_block:
            console.error("blocked — override with: git merge --no-verify")
            raise typer.Exit(code=int(ExitCode.POLICY_BLOCK))
    console.success(f"merge-check passed (risk {result['risk_score']:.2f})")


@app.command(name="post-merge")
def post_merge_cmd(ff: str = typer.Option("0")):
    cfg = load_config()
    branch = current_branch()

    if not Path(".git/MERGE_MSG").exists() and ff == "1":
        return  # fast-forward, nothing merged to record

    try:
        diff = get_raw_diff(base="HEAD@{1}", head="HEAD")
        commits = get_commit_messages(base="HEAD@{1}", head="HEAD")
    except GitCommandError as e:  # no reflog entry (fresh clone / expired) - nothing to record
        console.warn(f"post-merge: could not read the merge range, skipping memory update ({e})")
        return
    state = GitScribeState(branch_name=branch, raw_diff=diff, commit_messages=commits)

    files = diff_parser_node(state, cfg)
    state.files_changed = files["files_changed"]
    summary = summarizer_node(state)
    memory.save_pr(branch, title=f"Merged: {branch}", body="\n".join(summary["change_summary"]))

    if cfg.get("hooks", {}).get("post_merge", {}).get("auto_tag", False):
        bump = hook_utils.BUMP_FILE.read_text().strip() if hook_utils.BUMP_FILE.exists() else "patch"
        tag = hook_utils.next_tag(bump)
        proc.run_inherit(["git", "tag", "--", tag])
        print(f"gitscribe: tagged {tag} ({bump})")
        if cfg["hooks"]["post_merge"].get("push_tag", False):
            proc.run_inherit(["git", "push", "origin", "--", tag])


@app.command(name="commit-msg")
def commit_msg_cmd(msg_file: str = typer.Argument(...)):
    cfg = load_config()
    if not cfg.get("hooks", {}).get("commit_msg", {}).get("enabled", True):
        return

    raw = Path(msg_file).read_text()
    subject = raw.splitlines()[0] if raw.splitlines() else ""
    if subject.startswith(("Merge ", "Revert ")):
        return

    settings = cfg.get("commit_message")
    problem = hook_utils.validate_subject(subject, settings)
    if problem:
        print(f"✗ {problem}\n  {subject}", file=sys.stderr)
        print("  format: <type>(<scope>)!: <description>", file=sys.stderr)
        print(f"  types: {' '.join(hook_utils.commit_types(settings))}", file=sys.stderr)
        raise typer.Exit(code=int(ExitCode.POLICY_BLOCK))

    bump = hook_utils.bump_for_commit(subject, raw, settings)
    hook_utils.BUMP_FILE.write_text(bump)


@app.command(name="merge-conflict")
def merge_conflict_cmd():
    files = hook_utils.conflicted_files()
    if not files:
        console.success("no conflicts detected")
        return
    console.warn(f"{len(files)} file(s) with conflicts:")
    for f in files:
        console.line(f"  - {f}", severity="warning")


@app.command(name="merge-preview")
def merge_preview_cmd(
    branch: str = typer.Argument(..., help="Branch to speculatively merge"),
    base: str = typer.Option("HEAD", help="Ref to merge into (defaults to the current branch)"),
    json_output: bool = typer.Option(False, "--json", help="Emit machine-readable JSON instead of formatted text"),
):
    """Speculatively merge `branch` into `base` inside a disposable worktree
    and, if it conflicts, propose a resolution per hunk grounded in blast
    radius and each branch's recovered PR intent. Never touches your real
    working tree, index, or branches — nothing here is auto-applied.

    Also available as `git merge-preview <branch>` after `gitscribe init`.
    """
    cfg = load_config()
    require_api_key()
    try:
        ours = current_branch()
        report = run_merge_preview(cfg, ours_branch=ours, theirs_branch=branch, base_ref=base)
    except (WorktreeError, MissingAPIKeyError, GitCommandError) as e:
        console.error(str(e))
        raise typer.Exit(1) from e

    if json_output:
        typer.echo(report.model_dump_json(indent=2))
        return

    if report.clean:
        console.success(f"no conflicts merging '{branch}' into '{ours}'")
        return

    console.warn(
        f"{report.total_hunks} conflict(s) across {len(report.files)} file(s) "
        f"merging '{branch}' into '{ours}'"
    )
    for file_report in report.files:
        console.info(f"\n{file_report.file}")
        if not file_report.resolutions:
            console.line("  binary or unparseable - resolve manually", severity="warning")
            continue

        for res in file_report.resolutions:
            tag = "escalated" if res.escalated else "batch"
            severity = "info" if res.confidence == "high" else "warning"
            console.line(f"  hunk {res.hunk_index} - confidence: {res.confidence} ({tag})", severity=severity)
            console.info(f"    {res.rationale}")
            if res.confidence == "high":
                console.info("    proposed resolution:")
                for line in res.resolved_text.splitlines():
                    console.info(f"      {line}")
            else:
                console.info("    -> flagged for manual review, not shown as a proposal")

    console.info(
        f"\n{report.total_safe}/{report.total_hunks} hunk(s) high-confidence. "
        "Nothing has been applied — this is a preview. Run the real merge "
        "yourself once you've reviewed it."
    )

from gitscribe.config_cmd import config_app  # noqa: E402 - registered last; light import

app.add_typer(config_app, name="config")

tools_app = typer.Typer(help="Scanner binaries: where they come from, pinned versions, SHA-256 verification.")


def _tool_error(exc: Exception) -> typer.Exit:
    console.error(str(exc))
    return typer.Exit(1)


@tools_app.command("list")
def tools_list(json_output: bool = typer.Option(False, "--json", help="Machine-readable output")):
    """Show each scanner: managed, system or missing; version; pin status."""
    from gitscribe.core import tools

    rows = tools.status_all(check_version=True)
    if json_output:
        typer.echo(json.dumps({"mode": tools.mode(), "tools": [r.as_dict() for r in rows]}, indent=2))
        return
    console.info(f"mode: {tools.mode()}  (user-level `tools.mode` or GITSCRIBE_TOOLS_MODE)")
    for r in rows:
        where = {"managed": "managed", "system": "system (PATH)", "tampered": "managed (FAILED VERIFICATION)"}.get(r.source, "not available")
        ver = f" {r.version}" if r.version else ""
        pin = f"  pinned {r.pinned_version}" if r.pinned_version else "  unpinned"
        console.line(f"  {r.name:<12} {where}{ver}{pin}", "info" if r.usable else "warning")
        if r.reason:
            console.line(f"      → {r.reason}", "warning")
        elif not r.usable:
            console.line(f"      → {tools.KNOWN_TOOLS[r.name]['hint']}", "info")


@tools_app.command("pin")
def tools_pin(
    name: str = typer.Argument(..., help="osv-scanner | betterleaks"),
    version: str = typer.Option(..., "--version", help="Version being pinned"),
    url: str = typer.Option(..., "--url", help="https URL of the publisher's release artifact"),
    sha256: str = typer.Option(..., "--sha256", help="SHA-256 from the publisher's release page"),
    platform_name: str | None = typer.Option(None, "--platform", help="e.g. linux-x86_64 (default: this machine)"),
    archive: str = typer.Option("none", "--archive", help="none | tar.gz | zip"),
    member: str | None = typer.Option(None, "--member", help="Path of the binary inside the archive"),
    min_version: str | None = typer.Option(None, "--min-version", help="Refuse PATH binaries older than this"),
):
    """Record a pinned artifact in your user-level lock. Nothing is downloaded."""
    from gitscribe.core import tools

    try:
        path = tools.pin(name, version=version, url=url, sha256=sha256, platform_name=platform_name,
                         archive=archive, member=member, min_version=min_version)
    except tools.ToolError as exc:
        raise _tool_error(exc) from exc
    console.success(f"pinned {name} {version} for {platform_name or tools.platform_key()} in {path}")
    console.info(f"next: gitscribe tools install {name}")


@tools_app.command("install")
def tools_install(
    name: str = typer.Argument(...),
    from_file: Path | None = typer.Option(None, "--from-file", help="Offline: a downloaded artifact; must match the pinned SHA-256"),
    force: bool = typer.Option(False, "--force", help="Reinstall"),
):
    """Install the pinned artifact (https, consent, SHA-256 verified) or an offline file."""
    from gitscribe.core import tools

    try:
        if from_file:
            path = tools.install_from_file(name, from_file, force=force)
        else:
            path = tools.install(name, cfg=None, force=force)
    except tools.ToolError as exc:
        raise _tool_error(exc) from exc
    console.success(f"{name} installed and verified: {path}")


@tools_app.command("verify")
def tools_verify(name: str | None = typer.Argument(None, help="Default: every tool")):
    """Re-verify managed binaries against their pinned SHA-256. Exit 1 if any fails."""
    from gitscribe.core import tools

    bad = 0
    try:
        rows = [tools.resolve(name, deep=True)] if name else tools.status_all(check_version=False, deep=True)
    except tools.ToolError as exc:
        raise _tool_error(exc) from exc
    for r in rows:
        if r.status == "tampered":
            bad += 1
            console.error(f"{r.name}: {r.reason}")
        elif r.source == "managed":
            console.success(f"{r.name}: managed binary verified")
        else:
            console.info(f"{r.name}: no managed binary ({r.source})")
    if bad:
        raise typer.Exit(1)


@tools_app.command("remove")
def tools_remove(name: str = typer.Argument(...)):
    """Delete the managed copies of a tool."""
    from gitscribe.core import tools

    try:
        removed = tools.remove(name)
    except tools.ToolError as exc:
        raise _tool_error(exc) from exc
    console.success(f"removed managed {name}") if removed else console.info(f"no managed {name} to remove")


app.add_typer(tools_app, name="tools")


@app.command()
def purge(
    all_repos: bool = typer.Option(False, "--all", help="Every repository's GitScribe data, not just this one's"),
    include_tools: bool = typer.Option(False, "--include-tools", help="Also remove managed scanner binaries and the tools lock"),
    include_models: bool = typer.Option(False, "--include-models", help="Also remove downloaded embedding/local-AI models"),
    dry_run: bool = typer.Option(False, "--dry-run", help="List what would be removed and remove nothing"),
    yes: bool = typer.Option(False, "--yes", "-y", help="Do not ask for confirmation"),
    json_output: bool = typer.Option(False, "--json"),
):
    """Delete everything GitScribe derived from or recorded about this repository (index, call graph,
    embeddings, PR memory, logs, scratch worktrees, egress ledger). Never touches the repository."""
    from gitscribe.core import purge as purge_mod

    pl = purge_mod.plan("all" if all_repos else "repo", include_tools=include_tools, include_models=include_models)
    size_kb = pl.size() / 1024
    if json_output and dry_run:
        typer.echo(json.dumps({"targets": [str(t) for t in pl.targets], "bytes": pl.size(), "notes": pl.notes}, indent=2))
        return
    if not pl.targets:
        console.info("nothing to purge")
        for note in pl.notes:
            console.info(note)
        return
    for t in pl.targets:
        console.line(f"  {t}", "info")
    console.info(f"{len(pl.targets)} item(s), {size_kb:,.0f} KiB")
    for note in pl.notes:
        console.info(note)
    if dry_run:
        return
    if not yes:
        if not sys.stdin.isatty():
            console.error("refusing to delete in a non-interactive session without --yes")
            raise typer.Exit(2)
        if not typer.confirm("Delete these?", default=False):
            raise typer.Exit(1)
    try:
        res = purge_mod.execute(pl, include_models=include_models)
    except purge_mod.PurgeRefused as exc:
        console.error(str(exc))
        raise typer.Exit(1) from exc
    if json_output:
        typer.echo(json.dumps({"removed": res.removed, "failed": res.failed, "bytes_freed": res.bytes_freed}, indent=2))
    else:
        console.success(f"removed {len(res.removed)} item(s), freed {res.bytes_freed / 1024:,.0f} KiB")
        for path, why in res.failed:
            console.error(f"could not remove {path}: {why}")
    if not res.ok:
        raise typer.Exit(1)


egress_app = typer.Typer(help="What GitScribe sends off this machine, and what is blocked.")


@egress_app.command("status")
def egress_status(json_output: bool = typer.Option(False, "--json")):
    """Current egress policy: offline switch, downloads, never-send list, ledger."""
    from gitscribe.core import egress_gateway as gw

    listed = gw.never_send_repo()
    info = {
        "offline": gw.is_offline(),
        "downloads_allowed": gw.downloads_allowed(),
        "this_repo_never_send": listed,
        "never_send_globs": list(gw.never_send_globs()),
        "ledger": str(gw.ledger_path()),
        "ledger_entries": len(gw.read_ledger(limit=10**9)),
    }
    if json_output:
        typer.echo(json.dumps(info, indent=2))
        return
    console.info(f"offline:            {'yes' if info['offline'] else 'no'}  (egress.offline / GITSCRIBE_OFFLINE)")
    console.info(f"downloads allowed:  {'yes' if info['downloads_allowed'] else 'no (prompt, never in hooks/CI)'}")
    console.info(f"this repo:          {'NEVER SEND (' + listed + ')' if listed else 'hosted-model calls permitted when an LLM feature is used'}")
    console.info(f"never-send globs:   {', '.join(info['never_send_globs']) or '(none; built-in deny-list always applies)'}")
    console.info(f"ledger:             {info['ledger_entries']} entries in {info['ledger']}")


@egress_app.command("log")
def egress_log(
    limit: int = typer.Option(50, "--limit", "-n", help="Most recent entries"),
    kind: str | None = typer.Option(None, "--kind", help="llm | download | scanner | ..."),
    json_output: bool = typer.Option(False, "--json"),
):
    """Every recorded outbound call: time, kind, destination, size. Never payload text."""
    from gitscribe.core import egress_gateway as gw

    rows = [r for r in gw.read_ledger(limit=10**9) if not kind or r.get("kind") == kind][-limit:]
    totals: dict[str, int] = {}
    for r in rows:
        totals[r.get("destination", "?")] = totals.get(r.get("destination", "?"), 0) + int(r.get("bytes", 0))
    if json_output:
        typer.echo(json.dumps({"entries": rows, "bytes_by_destination": totals}, indent=2))
        return
    if not rows:
        console.info("no outbound calls recorded for this repository")
        return
    for r in rows:
        extra = f"  {r['detail']}" if r.get("detail") else ""
        status = "" if r.get("status") == "ok" else f"  [{r.get('status')}]"
        console.line(f"  {r.get('ts', '?')}  {r.get('kind', '?'):<9} {r.get('destination', '?'):<28} {int(r.get('bytes', 0)):>9} B{status}{extra}", "info")
    console.info("\nbytes by destination: " + ", ".join(f"{d} {b:,}" for d, b in sorted(totals.items())))


app.add_typer(egress_app, name="egress")

if __name__ == "__main__":
    app()
