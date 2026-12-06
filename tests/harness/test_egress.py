"""Pre-send filter (security.md section 3, tests: seeded fake secrets, deny-list)."""

import pytest

from gitscribe.core.egress import guard_paths, is_denied, prepare_payload, redact
from gitscribe.core.llm_client import _prepare_model_input

SEEDED = {
    "aws": "AKIAIOSFODNN7EXAMPLE",
    "github": "ghp_" + "a" * 36,
    "openai-style": "sk-" + "b" * 32,
    "groq-style": "gsk_" + "c" * 32,
    "bearer": "Bearer " + "d" * 32,
}


@pytest.mark.parametrize("name,secret", SEEDED.items())
def test_seeded_secrets_are_removed(name, secret):
    out = redact(f"x = '{secret}'\nprint(1)\n")
    assert secret not in out.text and out.total >= 1
    assert "print(1)" in out.text


def test_private_key_block_removed():
    block = "-----BEGIN RSA PRIVATE KEY-----\nMIIEvQIBADANBg\n-----END RSA PRIVATE KEY-----"
    assert "MIIEvQ" not in redact(f"a\n{block}\nb").text


def test_assignment_value_removed_key_kept():
    out = redact('DB_PASSWORD = "hunter2hunter2"').text
    assert "hunter2" not in out and "DB_PASSWORD" in out


def test_redaction_is_idempotent_and_leaves_normal_code():
    code = "def f(token_count):\n    return token_count + 1\n"
    assert redact(code).text == code
    once = redact("API_KEY=abcdef123456").text
    assert redact(once).text == once


@pytest.mark.parametrize("path", [".env", "a/.env.local", "keys/id_rsa", "c/server.pem", "~/.netrc"])
def test_denied_paths(path):
    assert is_denied(path)


@pytest.mark.parametrize("path", [".env.example", "src/a.py", "docs/environment.md"])
def test_allowed_paths(path):
    assert not is_denied(path)


def test_prepare_payload_refuses_denied_files():
    with pytest.raises(PermissionError):
        prepare_payload("x", [".env"])


def test_model_boundary_redacts_chat_messages():
    from langchain_core.messages import HumanMessage
    from langchain_core.prompt_values import ChatPromptValue

    secret = SEEDED["github"]
    prompt = ChatPromptValue(messages=[HumanMessage(content=f"patch: {secret}")])
    sanitized = _prepare_model_input(prompt)
    assert secret not in sanitized[0].content
    assert "[REDACTED:github-token]" in sanitized[0].content


def test_hosted_model_call_redacts_before_invoke(monkeypatch):
    import langchain.chat_models

    from gitscribe.core.llm_client import build_chat_model

    seen = []

    class FakeModel:
        def invoke(self, value):
            seen.append(value)
            return "ok"

    monkeypatch.setenv("API_KEY", "test-key")
    monkeypatch.setattr(langchain.chat_models, "init_chat_model", lambda **kwargs: FakeModel())
    model = build_chat_model({"llm": {"provider": "groq"}}, "fake")
    assert model.invoke(f"patch: {SEEDED['github']}") == "ok"
    assert SEEDED["github"] not in seen[0]


def test_guard_paths_refuses_private_source():
    with pytest.raises(PermissionError):
        guard_paths(["src/app.py", ".env.local"])
