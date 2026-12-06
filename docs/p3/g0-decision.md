# Decision gate G0 — Python-only vs Go-fronted
The user directed integration of the upgrade package on 2026-12-06. The Go front door is integrated as an optional binary and exercised in CI; Python remains the installed entry point. A measured decision to make Go the default is still pending.

| Trigger | Threshold | Measured | Source |
|---|---|---|---|
| Hook latency over budget after P2 (fast path, no findings) | > ~200 ms | _TBD_ | `scripts/p0_profile.py` + hook timing |
| Python install reported as the blocker | user reports | _TBD_ | issues/support |
| Demand for AI-free `verify`/`lint` with no Python | yes/no | _TBD_ | users |
| Second maintainer available for Go | yes/no | _TBD_ | team |

Comparison to record: Python-only (optional daemon) vs Go-fronted on hook latency, install friction, footprint.
Decision: optional Go integration; no default cutover. Recorded from user direction: 2026-12-06.
