"""Local ONNX embeddings for indexed Python symbols.

The runtime and model are loaded only when semantic retrieval is requested.
Without the optional dependencies or model files, callers can use lexical search.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import TYPE_CHECKING

from gitscribe.core.indexer.parser import Symbol

if TYPE_CHECKING:
    import numpy as np

MODEL_NAME = "all-MiniLM-L6-v2"
MODEL_REPO = "Xenova/all-MiniLM-L6-v2"
MODEL_REVISION = "751bff37182d3f1213fa05d7196b954e230abad9"
MODEL_FILES = {
    "model_quantized.onnx": (
        "onnx/model_quantized.onnx",
        "afdb6f1a0e45b715d0bb9b11772f032c399babd23bfc31fed1c170afc848bdb1",
    ),
    "tokenizer.json": (
        "tokenizer.json",
        "da0e79933b9ed51798a3ae27893d3c5fa4a201126cef75586296df9b4d2c62a0",
    ),
}
_LOCAL_MODEL_CACHE: dict[str, object] = {}


class EmbeddingsUnavailable(RuntimeError):
    """The optional local model cannot be loaded; lexical search remains available."""


def _model_dir() -> Path:
    root = Path(os.environ.get("GITSCRIBE_HOME", Path.home() / ".cache" / "gitscribe"))
    return root / "embeddings" / MODEL_NAME


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ensure_file(name: str, remote: str, expected: str) -> Path:
    destination = _model_dir() / name
    if destination.exists() and _sha256(destination) == expected:
        return destination
    destination.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://huggingface.co/{MODEL_REPO}/resolve/{MODEL_REVISION}/{remote}"
    fd, temporary = tempfile.mkstemp(prefix=f".{name}.", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as output, urllib.request.urlopen(url, timeout=30) as response:
            while chunk := response.read(1024 * 1024):
                output.write(chunk)
        temp_path = Path(temporary)
        if _sha256(temp_path) != expected:
            raise EmbeddingsUnavailable(f"checksum mismatch for {name}")
        temp_path.replace(destination)
    except (OSError, TimeoutError, urllib.error.URLError) as exc:
        raise EmbeddingsUnavailable(f"ONNX model unavailable: {exc}") from exc
    finally:
        Path(temporary).unlink(missing_ok=True)
    return destination


class _OnnxModel:
    def __init__(self, session: object, tokenizer: object) -> None:
        self.session = session
        self.tokenizer = tokenizer
        self.inputs = {item.name for item in session.get_inputs()}

    def encode(self, texts: list[str], convert_to_numpy: bool = True) -> np.ndarray:
        import numpy as np

        if not texts:
            return np.empty((0, 384), dtype=np.float32)
        vectors = []
        for start in range(0, len(texts), 32):
            encodings = self.tokenizer.encode_batch(texts[start : start + 32])
            ids = np.asarray([item.ids for item in encodings], dtype=np.int64)
            mask = np.asarray([item.attention_mask for item in encodings], dtype=np.int64)
            inputs = {"input_ids": ids, "attention_mask": mask}
            if "token_type_ids" in self.inputs:
                inputs["token_type_ids"] = np.asarray(
                    [item.type_ids for item in encodings], dtype=np.int64
                )
            hidden = self.session.run(None, inputs)[0]
            if hidden.ndim == 3:
                weights = mask[..., None]
                pooled = (hidden * weights).sum(axis=1) / np.maximum(weights.sum(axis=1), 1)
            else:
                pooled = hidden
            pooled = pooled.astype(np.float32)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            vectors.append(pooled / np.maximum(norms, 1e-12))
        return np.concatenate(vectors)


def _get_local_model(model_name: str):
    if model_name != MODEL_NAME:
        raise EmbeddingsUnavailable(f"unsupported local ONNX model: {model_name}")
    if model_name not in _LOCAL_MODEL_CACHE:
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise EmbeddingsUnavailable(
                "ONNX embeddings are not installed; run: pip install 'gitscribe[local-embeddings]'"
            ) from exc
        model_path = _ensure_file("model_quantized.onnx", *MODEL_FILES["model_quantized.onnx"])
        tokenizer_path = _ensure_file("tokenizer.json", *MODEL_FILES["tokenizer.json"])
        try:
            ort.disable_telemetry_events()
            tokenizer = Tokenizer.from_file(str(tokenizer_path))
            tokenizer.enable_truncation(max_length=256)
            tokenizer.enable_padding()
            session = ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])
        except Exception as exc:
            raise EmbeddingsUnavailable(f"could not load ONNX embeddings: {exc}") from exc
        _LOCAL_MODEL_CACHE[model_name] = _OnnxModel(session, tokenizer)
    return _LOCAL_MODEL_CACHE[model_name]


def _symbol_to_text(sym: Symbol) -> str:
    scope = f"{sym.parent}." if sym.parent else ""
    parts = [f"{sym.kind} {scope}{sym.name}", f"file: {sym.file}"]
    if sym.docstring:
        parts.append(f"docstring: {sym.docstring}")
    if sym.snippet:
        parts.append(f"code: {sym.snippet}")
    if sym.calls:
        parts.append("calls: " + ", ".join(sym.calls[:10]))
    if sym.bases:
        parts.append("inherits: " + ", ".join(sym.bases))
    return " | ".join(parts)


def embed_symbols_local(symbols: list[Symbol], model_name: str = MODEL_NAME) -> list[np.ndarray]:
    model = _get_local_model(model_name)
    return list(model.encode([_symbol_to_text(s) for s in symbols], convert_to_numpy=True))


def embed_symbols_hosted(symbols: list[Symbol], cfg: dict) -> list[np.ndarray]:
    raise NotImplementedError("Hosted embeddings are not implemented.")


def embed_symbols(symbols: list[Symbol], cfg: dict) -> list[np.ndarray]:
    provider = cfg.get("embedding", {}).get("provider", "local")
    model_name = cfg.get("embedding", {}).get("model", MODEL_NAME)
    if provider == "local":
        return embed_symbols_local(symbols, model_name)
    if provider == "hosted":
        return embed_symbols_hosted(symbols, cfg)
    raise ValueError(f"Unknown embedding.provider: {provider!r}")


def vector_to_blob(vec: np.ndarray) -> bytes:
    import numpy as np

    return vec.astype(np.float32).tobytes()


def blob_to_vector(blob: bytes) -> np.ndarray:
    import numpy as np

    return np.frombuffer(blob, dtype=np.float32)


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    import numpy as np

    denom = (np.linalg.norm(a) * np.linalg.norm(b)) or 1e-10
    return float(np.dot(a, b) / denom)
