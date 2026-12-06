# GitScribe Go front door (optional)

The Go binary is an optional entry point. The Python package remains required for existing commands.
The Go package is tested in CI but is not yet distributed as an installed binary. Build it locally
and put `gitscribe-go` on your PATH, or rename it to `gitscribe` after installation if desired.

- Go-native: `front-door-version`, `doctor`, `daemon start|stop|status|run`.
- Everything else: passthrough to the unchanged Python CLI (stdio inherited, exit code propagated). `--version` and every Python flag are untouched.
- `--via-daemon <cmd>`: non-interactive run through the per-user daemon (Unix only; on Windows, use a normal direct command).
- Protocol: NDJSON JSON-RPC 2.0 over worker stdio, `protocol.Version = 1`, mismatch fails closed. One worker per repo root.

```
cd go && go vet ./... && go test ./... && go build -o gitscribe-go ./cmd/gitscribe
```
Set `GITSCRIBE_PYTHON` to the Python interpreter where GitScribe is installed if `python3` on PATH is different.
Build name is `gitscribe-go` while the Python console script `gitscribe` exists.

Normal commands directly invoke Python. Use `--via-daemon` only for non-interactive commands; its output is
captured and bounded by the worker protocol.
