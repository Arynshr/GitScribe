"""LLM-side fault handling: 429 / timeout / bad output routing and key hygiene."""

from __future__ import annotations

import pytest

from gitscribe.core.failure_router import classify_failure, route_after_failure
from gitscribe.core.state import GitScribeState

pytestmark = pytest.mark.fault_injection
CFG = {"failure_handling": {"max_retries": 2}}


@pytest.mark.parametrize("msg,expected", [
    ("Error code: 429 - rate limit exceeded", "rate_limit"),
    ("Request timed out.", "timeout"),
    ("ReadTimeout: upstream", "timeout"),
    ("```json {broken", "bad_output"),
    ("", "bad_output"),
])
def test_classification(msg, expected):
    assert classify_failure(msg) == expected


@pytest.mark.parametrize("ftype,attempts,route", [
    ("rate_limit", 0, "retry_same_model"),
    ("timeout", 1, "retry_same_model"),
    ("bad_output", 0, "retry_fallback_model"),
    ("rate_limit", 2, "template_fallback"),
    ("bad_output", 5, "template_fallback"),
    ("none", 0, "template_fallback"),
])
def test_routing_always_terminates_in_fallback(ftype, attempts, route):
    state = GitScribeState(failure_type=ftype, attempt_count=attempts)
    assert route_after_failure(state, CFG) == route


def test_placeholder_key_is_treated_as_absent(monkeypatch):
    from gitscribe.core.llm_client import MissingAPIKeyError, build_chat_model

    monkeypatch.setenv("API_KEY", "your_api_key_here")
    with pytest.raises(MissingAPIKeyError):
        build_chat_model({"llm": {"provider": "groq"}}, "m")
