# ADR 0006 — Config trust levels (proposed, NOT implemented)
Status: proposed. Needs human review (security.md §5, R3).
**Problem.** `core/llm_client.build_chat_model` takes `provider`/`base_url` from the repo-level `config.yaml`; a cloned hostile repo can redirect prompts. (`validation/config.py` already reads the validation config from the pre-change ref for hooks; the LLM path has no equivalent.)
**Proposal.** User-level config (`GITSCRIBE_CONFIG`, then `~/.config/gitscribe/config.yaml`) is the only source of `llm.provider`, `llm.base_url`, `embedding.provider`, egress enablement and scanner commands; repo-level `config.yaml` may set only non-sensitive keys (ignore globs, thresholds, enabled checks), with a warning when it tries more. TLS required except loopback.
**Why not done now.** It changes where every existing user's config is read from (migration + docs) and needs the egress-gateway design (security §3) so both land together.
