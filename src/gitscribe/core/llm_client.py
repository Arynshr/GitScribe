"""
Provider-agnostic chat model factory.
"""

import os
import re

from urllib.parse import urlparse

from gitscribe.core import egress_gateway
from gitscribe.core.egress import prepare_payload


class MissingAPIKeyError(RuntimeError):
    """Raised when no API_KEY is set in the environment."""


_PLACEHOLDER = re.compile(r"(?i)^\s*(your[_-].*|<.*>|changeme|change[_-]me|xxx+|todo|none|null)\s*$")


def is_placeholder_key(value: str | None) -> bool:
    """Empty or template values (.env.example's `your_api_key_here`) count as absent."""
    return not value or not value.strip() or bool(_PLACEHOLDER.match(value))


def _prepare_model_input(value):
    """Redact text at the last shared boundary before a hosted model call."""
    if isinstance(value, str):
        return prepare_payload(value).text
    if isinstance(value, list):
        return [_prepare_model_input(item) for item in value]
    if isinstance(value, tuple) and len(value) == 2 and isinstance(value[1], str):
        return (value[0], prepare_payload(value[1]).text)
    if hasattr(value, "to_messages"):
        return [_prepare_model_input(message) for message in value.to_messages()]
    if hasattr(value, "content") and isinstance(value.content, str) and hasattr(value, "model_copy"):
        return value.model_copy(update={"content": prepare_payload(value.content).text})
    return value


def build_chat_model(cfg: dict, model_name: str, temperature: float = 0.0):
    """Build a chat model for `model_name` using cfg["llm"]["provider"]/["base_url"]."""
    base_url = cfg["llm"].get("base_url")
    # Offline switch and TLS-except-loopback (security.md sections 3-4).
    egress_gateway.guard_llm_call(cfg, base_url)

    api_key = os.environ.get("API_KEY")
    if is_placeholder_key(api_key):
        raise MissingAPIKeyError(
            "API_KEY not set. Run `gitscribe init` or `export API_KEY=<your-key>`."
        )

    from langchain.chat_models import init_chat_model  # lazy: heavy import
    from langchain_core.runnables import RunnableLambda

    kwargs = {
        "model": model_name,
        "model_provider": cfg["llm"].get("provider", "groq"),
        "api_key": api_key,
        "temperature": temperature,
    }

    if base_url:
        kwargs["base_url"] = base_url

    model = init_chat_model(**kwargs)
    destination = (urlparse(base_url).hostname if base_url else None) or kwargs["model_provider"]

    def _invoke(value):
        prepared = _prepare_model_input(value)
        # Ledger: destination + size only, never the payload.
        egress_gateway.record("llm", destination, egress_gateway.payload_bytes(prepared), detail=model_name)
        return model.invoke(prepared)

    return RunnableLambda(_invoke)
