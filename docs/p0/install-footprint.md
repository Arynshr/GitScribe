# Local install footprint snapshot

Measured on this Linux/Python 3.13 development host. Values vary by platform
and installation method.

| Environment | Measurement | Size |
|---|---|---:|
| Base CLI | `du -sh` of the temporary base environment's `site-packages` | 72 MB |
| All extras before unused AI removal | Sum of distribution files in `baseline.json` | 281,827,144 bytes |
| All extras after unused AI removal | Same profiler, `after-prune.json` | 247,998,168 bytes |

The like-for-like profiler comparison is **33,828,976 bytes (32.3 MiB) less**.
It includes development dependencies in both runs. The base-install figure
uses a different measurement method and should not be compared directly with
those profiler totals.

The base environment was checked to have no `numpy`, `onnxruntime`, `torch`, or
`sentence_transformers` modules. Its CLI help, indexing, and lexical search worked.
The all-extras environment passed a real quantized ONNX inference and an index/search smoke test.
`requirements.txt` now exports only base runtime dependencies. The ONNX runtime
and development tools remain available through their named extras.

Cold-start measurements for both all-extras snapshots are in `baseline.json`
and `after-prune.json`.
