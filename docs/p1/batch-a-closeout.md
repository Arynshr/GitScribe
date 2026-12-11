# Batch A closeout and Batch C starting limits

Batch A integrates the Windows scanner runner change and the base-install CI job. Its local Linux harness run recorded 108 passed, 1 expected failure (H13), and 0 failed. The [current harness report](harness_report.json) was regenerated after Batch B integration. H9/H10 remain marked `xfail` on Windows until that CI run is observed. The base-install job has not yet run in CI.

The five-run profile is [batch-a-profile.json](../p0/batch-a-profile.json). It was recorded on Python 3.13.7 under WSL2 with the development installation, including ONNX Runtime. Its installed-size total therefore does not measure a clean base installation.

| Measure | Observed | Batch C starting limit on this environment |
|---|---:|---:|
| `gitscribe --help` cold start, median of five | 251.4 ms | 300 ms |
| Slowest subcommand help median (`verify --help`) | 264.3 ms | 320 ms |
| CLI import, median of five | 252.3 ms | 310 ms |
| CLI import peak RSS, separate child | 43,468 KiB (42.4 MiB) | 55 MiB |
| Development install, sum of installed distribution files | 247,998,168 bytes (236.5 MiB) | 260 MiB |

These limits allow roughly 15–30% over the observed values and are regression guides for repeat measurements on the same environment. They are not cross-platform CI gates. Record a clean `.[dev]` profile before setting a base-install footprint limit, and measure an actual no-findings hook run before setting a hook-latency limit. The existing ~200 ms hook trigger in [G0](../p3/g0-decision.md) remains unverified by this profile.
