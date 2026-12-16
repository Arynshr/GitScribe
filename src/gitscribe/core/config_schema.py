import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator


class LLMConfig(BaseModel):
    provider: str = "groq"
    model: str
    fallback_model: str
    base_url: str | None = None
    temperature: float = Field(ge=0.0, le=2.0, default=0.2)
    max_tokens: int = Field(gt=0, default=1000)


class RetrievalConfig(BaseModel):
    min_prs: int = Field(gt=0, default=3)
    max_prs: int = Field(gt=0, default=10)
    branch_prefix_match: bool = True


class RiskClassifierConfig(BaseModel):
    enabled: bool = True
    trivial_threshold: float = Field(ge=0.0, le=1.0, default=0.15)
    structural_weight: float = Field(ge=0.0, le=1.0, default=0.3)


class FailureHandlingConfig(BaseModel):
    max_retries: int = Field(ge=0, default=2)
    retry_backoff_seconds: float = Field(ge=0, default=2)


class EmbeddingConfig(BaseModel):
    provider: str = "local"
    model: str = "all-MiniLM-L6-v2"


class EgressConfig(BaseModel):
    """Outbound-traffic policy. User-level config only: a repo-level `egress:`
    block is ignored (core/config_trust.py, security.md section 5)."""

    offline: bool = Field(
        default=False,
        description="Block every hosted-model call and download. Same as GITSCRIBE_OFFLINE=1.",
    )
    allow_downloads: bool = Field(
        default=False,
        description="Allow model/tool downloads without an interactive prompt. Hooks and CI "
        "never download unless this (or GITSCRIBE_ALLOW_DOWNLOADS=1) is set.",
    )
    never_send_repos: list[str] = Field(
        default_factory=list,
        description="Repository roots (or parent directories) whose content is never sent to a hosted "
        "model, however the LLM features are enabled. Example: [~/work/client-a].",
    )
    never_send_globs: list[str] = Field(
        default_factory=list,
        description="Extra file globs that are never included in a hosted-model prompt, in every repo, "
        "on top of the built-in deny-list (.env, keys, credentials). Example: [secrets/*, *.sql].",
    )


class DiagnosticsConfig(BaseModel):
    """Local operational records. Repo config cannot enable collection."""

    enabled: bool = Field(
        default=False, description="Write local operational records outside the repository."
    )
    retention_days: int = Field(
        ge=1, default=30, description="Remove expired operational records on the next write."
    )
    max_bytes: int = Field(
        ge=1,
        default=3_000_000,
        description="Maximum total bytes of local operational records per repository.",
    )


class ToolsConfig(BaseModel):
    """Where scanner binaries come from. User-level config only: a repo-level `tools:` block is
    ignored (core/config_trust.py, security.md section 5, ADR 0011)."""

    mode: Literal["auto", "managed", "system"] = Field(
        default="auto",
        description="auto: a verified managed copy if installed, else the binary on PATH. "
        "managed: only a SHA-256-verified managed copy (otherwise the scanner does not run). "
        "system: only PATH. Same as GITSCRIBE_TOOLS_MODE.",
    )


class IndexConfig(BaseModel):
    """What the code index covers and how large it may grow. Every limit is
    unset by default; a limit that is hit makes the run `partial` (reported by
    `gitscribe index`, `query` and `graph`) instead of truncating silently."""

    include: list[str] = Field(
        default_factory=list,
        description="Repo-relative subtrees to index (empty = whole repo). Example: [src/core, services/api].",
    )
    exclude: list[str] = Field(
        default_factory=list,
        description="Paths or globs to leave out (`*` also crosses `/`). Applied on top of .gitignore and ignore_patterns.",
    )
    max_files: int | None = Field(
        default=None, gt=0, description="Index at most this many files (first N by path)."
    )
    max_symbols: int | None = Field(
        default=None, gt=0, description="Stop parsing new files once the index holds this many symbols (checked per file)."
    )
    max_db_mb: float | None = Field(
        default=None, gt=0, description="Soft cap on the index file size; embeddings stop when the budget is used."
    )
    max_embed_symbols: int | None = Field(
        default=None, gt=0, description="Embed at most this many symbols; the rest stay searchable lexically."
    )
    hybrid_search: bool = Field(
        default=False,
        description="Fuse embedding and lexical rankings (reciprocal-rank fusion) in `query`. "
        "Off until the lexical-vs-embeddings ablation decides the default.",
    )


class CommitMessageConfig(BaseModel):
    """Commit-message policy used by `commit-msg`, `commit` and `commit-message`.
    Defaults reproduce the built-in Conventional Commits rules."""

    types: list[str] = Field(
        default_factory=lambda: ["feat", "fix", "build", "chore", "ci", "docs", "style", "refactor", "perf", "test"],
        min_length=1,
        description="Allowed commit types (lowercase words).",
    )
    scopes: list[str] = Field(
        default_factory=list,
        description="Allowed scopes; empty allows any [a-z0-9_-]+ scope.",
    )
    require_scope: bool = Field(default=False, description="Reject subjects without a (scope).")
    max_subject_length: int | None = Field(
        default=None,
        gt=0,
        le=200,
        description="Maximum length of the whole first line. Unset keeps the built-in limit "
        "(description at most 99 characters).",
    )

    @field_validator("types", "scopes")
    @classmethod
    def _lowercase_words(cls, values: list[str]) -> list[str]:
        for value in values:
            if not re.fullmatch(r"[a-z0-9_-]+", value):
                raise ValueError(f"{value!r}: use lowercase letters, digits, _ or -")
        return values


class MergePreviewConfig(BaseModel):
    escalate_below_confidence: Literal["high", "medium"] = "high"
    blast_radius_depth: int = Field(gt=0, default=2)
    worktree_cleanup: bool = True


class LintReviewConfig(BaseModel):
    enabled: bool = True


class ReviewIgnoreConfig(BaseModel):
    """Exclusions for `lint` and `review`. Security (`S*`) lint findings can never
    be hidden here; use `# noqa: S###` at the line. `verify` is not affected."""

    paths: list[str] = Field(
        default_factory=list,
        description="Files or globs left out of the agentic review and non-security lint results.",
    )
    rules: list[str] = Field(
        default_factory=list,
        description="Ruff rule codes or prefixes dropped from lint results (e.g. E501, D). `S*` is rejected.",
    )


class AgenticReviewConfig(BaseModel):
    enabled: bool = True
    max_context_tokens: int = Field(gt=0, default=6000)
    hops: int = Field(gt=0, default=2)
    sandboxed_timeout_seconds: int | None = Field(
        default=None,
        gt=0,
        description="Overrides the default local-model request timeout "
        "for `gitscribe review --sandboxed`, which can batch several "
        "files into one call and take longer on CPU inference. See "
        "core/analysis/rag.py:_sandboxed_ai_config.",
    )
    min_blast_radius_for_review: int | None = Field(
        default=None,
        description="Optional secondary gate: also escalate a file to the "
        "agentic pass if its max blast radius meets/exceeds this, even "
        "with no lint error findings. Off by default — a fixed threshold "
        "doesn't generalize across repos of different size/connectivity "
        "(e.g. one real repo measured had a MEDIAN blast radius of 5 "
        "across all functions, so a naive default of 5 gated nothing). "
        "If you enable this, measure your own repo's blast-radius "
        "distribution first and set it well above the median/p90, not a "
        "guessed number. Lint error findings remain the primary, "
        "repo-agnostic gate regardless of this setting.",
    )


class ReviewConfig(BaseModel):
    lint: LintReviewConfig = LintReviewConfig()
    agentic: AgenticReviewConfig = AgenticReviewConfig()
    ignore: ReviewIgnoreConfig = ReviewIgnoreConfig()


class PrePushHookConfig(BaseModel):
    block_on_risk: bool = False


class MergeCheckHookConfig(BaseModel):
    block_on_risk: bool = False


class PostMergeHookConfig(BaseModel):
    auto_tag: bool = False
    push_tag: bool = False


class CommitMsgHookConfig(BaseModel):
    enabled: bool = True


class HooksConfig(BaseModel):
    pre_push: PrePushHookConfig = PrePushHookConfig()
    merge_check: MergeCheckHookConfig = MergeCheckHookConfig()
    post_merge: PostMergeHookConfig = PostMergeHookConfig()
    commit_msg: CommitMsgHookConfig = CommitMsgHookConfig()


# --- validation (`gitscribe verify`) schema ---------------------------------
#
# This is the single place that defines the shape, defaults, and
# constraints of config.yaml's `validation:` block. Both
# `validation.config.load_validation_config` (validation-only callers) and
# `GitScribeConfig` as a whole (below) validate against these same models,
# so there is exactly one schema to edit no matter which loader a given
# command uses. `validation.mode` imports VALID_MODES/DEFAULT_MODE from
# here rather than redefining them, for the same reason.
Mode = Literal["static", "agentic", "both"]
VALID_MODES: tuple[Mode, ...] = ("static", "agentic", "both")
DEFAULT_MODE: Mode = "both"  # preserves pre-existing behavior when unspecified


class FileRule(BaseModel):
    path: str
    mode: Mode


class DeterministicValidationConfig(BaseModel):
    enabled: bool = True
    timeout_seconds: float = Field(
        gt=0,
        default=60,
        description="Wall-clock limit per scanner subprocess (ruff, "
        "pip-audit). Previously unbounded - a hung scanner could block "
        "the push/merge indefinitely.",
    )
    max_workers: int = Field(
        gt=0,
        default=4,
        description="Max scanner subprocesses run concurrently in the "
        "validation graph's execute node.",
    )
    scanners: list[Literal["ruff", "semgrep", "osv-scanner"]] | None = Field(
        default=None,
        description="Optional scanners to run; unset runs all. A scanner left out is "
        "reported as not run (scanner health), never as a clean result. The secret "
        "scan (betterleaks) and the path check are mandatory and cannot be disabled.",
    )
    betterleaks_live_validation: bool = Field(
        default=False,
        description="Passes --validation to Betterleaks, which calls out "
        "to each credential's own provider API (AWS, GitHub, etc.) to "
        "confirm it's actually live. Off by default: real network egress "
        "and third-party calls from what may be an unattended hook/CI "
        "run, not something to enable silently.",
    )
    semgrep_config: str = Field(
        default="p/default",
        description="Semgrep --config value. 'p/default' (the default) pulls "
        "rules from Semgrep's registry over the network on every run. Do not "
        "use 'auto': it requires metrics, which this scanner turns off. Set a "
        "local ruleset file/directory path for a fully offline setup.",
    )


class AIReviewValidationConfig(BaseModel):
    enabled: bool = True
    force: bool = Field(
        default=False,
        description="Deprecated compatibility setting. `verify` runs "
        "deterministic scanners only; use `review --sandboxed` for local "
        "AI review.",
    )
    provider: Literal["llamacpp"] = "llamacpp"
    model: str = "qwen2.5-coder-3b-instruct-q4_k_m"
    base_url: str = "http://127.0.0.1:8080"
    api_key_env: str = "VALIDATION_API_KEY"
    timeout_seconds: float = Field(
        gt=0,
        default=120,
        description="Per-model-request timeout. Not the run's total budget - "
        "see total_timeout_seconds/max_turns.",
    )
    max_context_tokens: int = Field(gt=0, default=6000)
    max_output_tokens: int = Field(gt=0, default=1200)
    max_file_chars: int = Field(gt=0, default=12000)
    max_turns: int = Field(
        gt=0,
        default=6,
        description="Max model requests for one review's tool-calling loop.",
    )
    total_timeout_seconds: float = Field(
        gt=0,
        default=300,
        description="Aggregate wall-clock budget across every turn of one review.",
    )


class ValidationConfig(BaseModel):
    enabled: bool = True
    fail_closed: bool = True
    fail_on: list[Literal["critical", "high", "medium", "low", "info"]] = Field(
        default_factory=lambda: ["critical", "high"]
    )
    block_secrets: bool = True
    block_new_vulnerabilities: bool = True
    # Ordered path->mode assignments for batching/pre-defining review scope.
    # First match wins; files matching nothing use DEFAULT_MODE ("both").
    file_rules: list[FileRule] = Field(default_factory=list)
    deterministic: DeterministicValidationConfig = DeterministicValidationConfig()
    ai: AIReviewValidationConfig = AIReviewValidationConfig()
    block_pr_generation: bool = Field(
        default=False,
        description="If True, a FAIL validation result (see "
        "core/validation_bridge.py) routes PR generation to "
        "template_fallback instead of calling the LLM. Off by default so "
        "existing `generate`/`create-pr` behavior is unchanged unless "
        "explicitly opted into.",
    )


class GitScribeConfig(BaseModel):
    llm: LLMConfig
    retrieval: RetrievalConfig = RetrievalConfig()
    risk_classifier: RiskClassifierConfig = RiskClassifierConfig()
    failure_handling: FailureHandlingConfig = FailureHandlingConfig()
    embedding: EmbeddingConfig = EmbeddingConfig()
    egress: EgressConfig = EgressConfig()
    diagnostics: DiagnosticsConfig = DiagnosticsConfig()
    tools: ToolsConfig = ToolsConfig()
    index: IndexConfig = IndexConfig()
    commit_message: CommitMessageConfig = CommitMessageConfig()
    merge_preview: MergePreviewConfig = MergePreviewConfig()
    review: ReviewConfig = ReviewConfig()
    hooks: HooksConfig = HooksConfig()
    validation: ValidationConfig = ValidationConfig()
    ignore_patterns: list[str] = Field(default_factory=list)

    def as_dict(self) -> dict:
        return self.model_dump()
