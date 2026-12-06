# ADR 0003 — Local embeddings are an optional extra with lexical fallback
Status: accepted (implemented with ONNX Runtime).
**Context.** The previous PyTorch embedding stack made installation large. The code index must remain useful without embeddings.
**Choice.** Extra `local-embeddings` now uses ONNX Runtime, tokenizers and NumPy with a pinned, checksum-verified quantized MiniLM model. If absent: `reindex` indexes symbols/edges without vectors and warns (run `gitscribe index --force` after installing); `search` falls back to deterministic lexical scoring (identifier-token overlap).
**Trade-off.** First-run `query` quality is lexical until the extra is installed. Ablation (embeddings vs lexical) on pinned repos is required before making this the documented default (phase.md §5).
**Reversal.** Move the dependency back to core; code paths remain harmless.
**Open.** Measure retrieval quality against the prior embedding implementation on pinned repositories before claiming parity.
