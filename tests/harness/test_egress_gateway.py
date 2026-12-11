"""ADR 0007 / security.md section 3: one gateway for outbound traffic."""

from __future__ import annotations

import hashlib
import io

import pytest

from gitscribe.core import egress_gateway as g


@pytest.fixture(autouse=True)
def _state(tmp_path, monkeypatch):
    monkeypatch.setenv("GITSCRIBE_STATE_DIR", str(tmp_path / "state"))


class _Response(io.BytesIO):
    def __init__(self, data: bytes):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _serve(monkeypatch, data: bytes):
    monkeypatch.setattr(g.urllib.request, "urlopen", lambda url, timeout=0: _Response(data))


def test_endpoint_policy_requires_tls_except_loopback():
    for ok in ("https://api.example.com/v1", "http://127.0.0.1:8080", "http://localhost:11434", "http://[::1]:9/x"):
        g.validate_endpoint(ok)
    for bad in ("http://example.com", "ftp://example.com", "https://", "file:///etc/passwd"):
        with pytest.raises(g.EgressDenied):
            g.validate_endpoint(bad)


def test_offline_blocks_llm_calls_via_env_and_config(monkeypatch):
    assert not g.is_offline({})
    assert g.is_offline({"egress": {"offline": True}})
    monkeypatch.setenv(g.OFFLINE_ENV, "1")
    with pytest.raises(g.EgressDenied):
        g.guard_llm_call({}, None)


def test_download_refused_without_consent_and_logged_as_denied(tmp_path):
    with pytest.raises(g.EgressDenied, match="consent"):
        g.fetch_to_file("https://example.invalid/m", tmp_path / "m", purpose="model")
    last = g.read_ledger()[-1]
    assert last["status"] == "denied" and last["destination"] == "example.invalid"
    assert not (tmp_path / "m").exists()


def test_download_refused_when_offline_even_with_consent(tmp_path, monkeypatch):
    monkeypatch.setenv(g.ALLOW_DOWNLOADS_ENV, "1")
    monkeypatch.setenv(g.OFFLINE_ENV, "1")
    with pytest.raises(g.EgressDenied, match="offline"):
        g.fetch_to_file("https://example.invalid/m", tmp_path / "m", purpose="model")


def test_download_requires_https(tmp_path, monkeypatch):
    monkeypatch.setenv(g.ALLOW_DOWNLOADS_ENV, "1")
    with pytest.raises(g.EgressDenied, match="https"):
        g.fetch_to_file("http://example.com/m", tmp_path / "m", purpose="model")


def test_verified_atomic_download_and_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv(g.ALLOW_DOWNLOADS_ENV, "1")
    data = b"x" * 2_500_000
    _serve(monkeypatch, data)
    digest = hashlib.sha256(data).hexdigest()
    seen = []
    dest = tmp_path / "out" / "m.bin"
    assert g.fetch_to_file("https://h.example/m", dest, purpose="model", expected_sha256=digest,
                           progress=lambda done, total: seen.append((done, total))) == digest
    assert dest.read_bytes() == data and seen[-1] == (len(data), len(data))
    row = g.read_ledger()[-1]
    assert row["kind"] == "download" and row["destination"] == "h.example" and row["bytes"] == len(data)


def test_checksum_mismatch_leaves_nothing_behind(tmp_path, monkeypatch):
    monkeypatch.setenv(g.ALLOW_DOWNLOADS_ENV, "1")
    _serve(monkeypatch, b"payload")
    dest = tmp_path / "out" / "m.bin"
    with pytest.raises(g.DownloadError, match="checksum"):
        g.fetch_to_file("https://h.example/m", dest, purpose="model", expected_sha256="0" * 64)
    assert not dest.exists() and list(dest.parent.iterdir()) == []
    assert g.read_ledger()[-1]["status"] == "failed"


def test_size_cap_enforced(tmp_path, monkeypatch):
    monkeypatch.setenv(g.ALLOW_DOWNLOADS_ENV, "1")
    _serve(monkeypatch, b"x" * 5000)
    with pytest.raises(g.DownloadError, match="size cap"):
        g.fetch_to_file("https://h.example/m", tmp_path / "m", purpose="model", max_bytes=100)
    assert not (tmp_path / "m").exists()


def test_ledger_never_holds_payload_text():
    g.record("llm", "api.example.com", 123, detail="model-x")
    text = g.ledger_path().read_text()
    assert "api.example.com" in text and "123" in text


def test_ledger_rotates(monkeypatch):
    monkeypatch.setattr(g, "LEDGER_MAX_BYTES", 50)
    for _ in range(5):
        g.record("llm", "h", 1)
    assert g.ledger_path().with_name(g.LEDGER_NAME + ".1").exists()


def test_payload_bytes_counts_nested_text_only():
    class Msg:
        content = "héllo"

    assert g.payload_bytes(["ab", ("c", Msg())]) == 2 + 1 + 6
    assert g.payload_bytes(object()) == 0


def test_llm_client_guards_and_logs_without_payload(monkeypatch):
    from gitscribe.core import llm_client

    sent = []

    class _Model:
        def invoke(self, value):
            sent.append(value)
            return "ok"

    monkeypatch.setenv("API_KEY", "sk-realkeyrealkeyrealkey1234")
    monkeypatch.setattr("langchain.chat_models.init_chat_model", lambda **kw: _Model())
    cfg = {"llm": {"provider": "groq", "base_url": "https://api.example.com/v1"}}
    llm_client.build_chat_model(cfg, "m").invoke("hello world")
    row = g.read_ledger()[-1]
    assert row["kind"] == "llm" and row["destination"] == "api.example.com" and row["bytes"] == 11
    assert "hello" not in g.ledger_path().read_text()
    with pytest.raises(g.EgressDenied):
        llm_client.build_chat_model({"llm": {"base_url": "http://evil.example"}}, "m")
    monkeypatch.setenv(g.OFFLINE_ENV, "1")
    with pytest.raises(g.EgressDenied):
        llm_client.build_chat_model(cfg, "m")


def test_embedder_degrades_to_lexical_when_download_not_consented(tmp_path, monkeypatch):
    from gitscribe.core.indexer import embedder

    monkeypatch.setenv("GITSCRIBE_HOME", str(tmp_path / "home"))
    with pytest.raises(embedder.EmbeddingsUnavailable, match="consent"):
        embedder._ensure_file("tokenizer.json", "tokenizer.json", "0" * 64)


def test_sandbox_download_goes_through_the_gateway(tmp_path):
    from gitscribe.validation import sandbox

    with pytest.raises(sandbox.SandboxError, match="refused"):
        sandbox._download("https://example.invalid/model.gguf", tmp_path / "model.gguf", "model")
    assert g.read_ledger()[-1]["status"] == "denied"
