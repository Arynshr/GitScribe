# ADR 0002 — Remove the unused validation AI dependency
Status: accepted. The earlier optional-extra decision is superseded.

`validation/ai.py` had no production importers. The `verify` graph has no AI
node, while `review --sandboxed` uses the local llama.cpp client in
`core/analysis/rag.py`. Keeping a second, unused AI implementation made the
all-extras install pull in the Pydantic AI and OpenAI SDK stacks.

The unused module, its tests, and the `ai-review` extra were removed. The
`all` extra remains as an alias for local ONNX embeddings. If a validation
AI pass is added later, it should be designed and tested as an active command
path before adding a framework dependency.
