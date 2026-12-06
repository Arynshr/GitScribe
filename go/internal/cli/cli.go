// Package cli is the Go front door's command dispatcher (ADR 0005).
//
// Go-native commands (`daemon`, `doctor`, `front-door-version`) never start
// Python or a worker. Everything else is a straight passthrough to the Python
// CLI with inherited stdio and the child's exit code (zero behaviour change).
// `--via-daemon` (first argument) routes a non-interactive run through the
// per-user daemon instead.
package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"time"

	"gitscribe/internal/daemon"
	"gitscribe/internal/protocol"
	"gitscribe/internal/worker"
)

// Version is the front door build version (set with -ldflags "-X").
var Version = "dev"

// Deps injects everything with side effects so tests can assert what is (not) started.
type Deps struct {
	Stdin          io.Reader
	Stdout, Stderr io.Writer
	Getenv         func(string) string
	Getwd          func() (string, error)
	Self           string                                                                   // path of this binary, for `daemon start`
	LookPython     func() (string, error)                                                   // resolve the Python interpreter
	Passthrough    func(py string, args []string, in io.Reader, out, errw io.Writer) (int, error)
	Daemon         DaemonAPI
}

// DaemonAPI is the subset of package daemon the CLI uses.
type DaemonAPI interface {
	Run(ctx context.Context, opts daemon.Options) error
	Start(self string) error
	Stop(ctx context.Context) error
	Status(ctx context.Context) (daemon.StatusInfo, error)
	Running() bool
	RunJob(ctx context.Context, p protocol.RunParams) (protocol.RunResult, error)
}

// Real wires package daemon into DaemonAPI.
type Real struct{}

func (Real) Run(ctx context.Context, o daemon.Options) error     { return daemon.Run(ctx, o) }
func (Real) Start(self string) error                             { return daemon.Start(self) }
func (Real) Stop(ctx context.Context) error                      { return daemon.Stop(ctx) }
func (Real) Status(ctx context.Context) (daemon.StatusInfo, error) { return daemon.Status(ctx) }
func (Real) Running() bool                                       { return daemon.Running() }
func (Real) RunJob(ctx context.Context, p protocol.RunParams) (protocol.RunResult, error) {
	return daemon.RunJob(ctx, p)
}

// LookPythonEnv resolves GITSCRIBE_PYTHON, else python3, else python.
func LookPythonEnv(getenv func(string) string, lookPath func(string) (string, error)) (string, error) {
	if p := getenv("GITSCRIBE_PYTHON"); p != "" {
		return p, nil
	}
	for _, name := range []string{"python3", "python"} {
		if p, err := lookPath(name); err == nil {
			return p, nil
		}
	}
	return "", errors.New("python not found: install Python 3.13+ or set GITSCRIBE_PYTHON")
}

// Run dispatches args (without argv[0]) and returns the process exit code.
func Run(args []string, d Deps) int {
	if len(args) > 0 {
		switch args[0] {
		case "front-door-version":
			fmt.Fprintf(d.Stdout, "gitscribe front door %s (protocol %d)\n", Version, protocol.Version)
			return 0
		case "daemon":
			return runDaemon(args[1:], d)
		case "doctor":
			return runDoctor(d)
		case "--via-daemon":
			return runViaDaemon(args[1:], d)
		}
	}
	return runPassthrough(args, d)
}

func runPassthrough(args []string, d Deps) int {
	py, err := d.LookPython()
	if err != nil {
		fmt.Fprintln(d.Stderr, "gitscribe:", err)
		return 127
	}
	code, err := d.Passthrough(py, args, d.Stdin, d.Stdout, d.Stderr)
	if err != nil {
		fmt.Fprintln(d.Stderr, "gitscribe:", err)
		return 127
	}
	return code
}

func runDaemon(args []string, d Deps) int {
	sub := "status"
	if len(args) > 0 {
		sub = args[0]
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	switch sub {
	case "start":
		if err := d.Daemon.Start(d.Self); err != nil {
			fmt.Fprintln(d.Stderr, "gitscribe: daemon start:", err)
			return 1
		}
		fmt.Fprintln(d.Stdout, "daemon running")
		return 0
	case "stop":
		if err := d.Daemon.Stop(ctx); err != nil {
			fmt.Fprintln(d.Stderr, "gitscribe: daemon stop:", err)
			return 1
		}
		fmt.Fprintln(d.Stdout, "daemon stopped")
		return 0
	case "status":
		st, err := d.Daemon.Status(ctx)
		if err != nil {
			fmt.Fprintln(d.Stdout, "daemon not running")
			return 1
		}
		fmt.Fprintf(d.Stdout, "daemon running pid=%d uptime=%ds repos=%d\n", st.PID, st.UptimeSec, len(st.Repos))
		return 0
	case "run": // foreground; used by `daemon start`
		py, err := d.LookPython()
		if err != nil {
			fmt.Fprintln(d.Stderr, "gitscribe:", err)
			return 127
		}
		if err := d.Daemon.Run(context.Background(), daemon.Options{PythonPath: py, IdleTimeout: 15 * time.Minute}); err != nil {
			fmt.Fprintln(d.Stderr, "gitscribe: daemon:", err)
			return 1
		}
		return 0
	}
	fmt.Fprintf(d.Stderr, "usage: gitscribe daemon [start|stop|status|run]\n")
	return 2
}

// runDoctor reports environment facts without starting Python or a worker.
func runDoctor(d Deps) int {
	fmt.Fprintf(d.Stdout, "front door: %s (protocol %d)\n", Version, protocol.Version)
	ok := true
	if py, err := d.LookPython(); err != nil {
		fmt.Fprintf(d.Stdout, "python: NOT FOUND (%v)\n", err)
		ok = false
	} else {
		fmt.Fprintf(d.Stdout, "python: %s\n", py)
	}
	if d.Daemon.Running() {
		fmt.Fprintln(d.Stdout, "daemon: running")
	} else {
		fmt.Fprintln(d.Stdout, "daemon: not running (optional)")
	}
	if !ok {
		return 1
	}
	return 0
}

func runViaDaemon(args []string, d Deps) int {
	if len(args) == 0 {
		fmt.Fprintln(d.Stderr, "usage: gitscribe --via-daemon <command> [args]")
		return 2
	}
	cwd, err := d.Getwd()
	if err != nil {
		fmt.Fprintln(d.Stderr, "gitscribe:", err)
		return 1
	}
	cwd, _ = filepath.Abs(cwd)
	if err := d.Daemon.Start(d.Self); err != nil {
		fmt.Fprintln(d.Stderr, "gitscribe: daemon unavailable:", err, "(run without --via-daemon)")
		return 1
	}
	env := worker.ForwardEnv() // single allowlist of credentials, injected per request
	res, err := d.Daemon.RunJob(context.Background(), protocol.RunParams{Argv: args, Cwd: cwd, Env: env})
	if err != nil {
		fmt.Fprintln(d.Stderr, "gitscribe: daemon run failed:", err)
		return 1
	}
	fmt.Fprint(d.Stdout, res.Stdout)
	fmt.Fprint(d.Stderr, res.Stderr)
	if res.Truncated {
		fmt.Fprintln(d.Stderr, "gitscribe: output truncated")
	}
	return res.ExitCode
}

// DefaultDeps returns production dependencies bound to the real process.
func DefaultDeps(self string, lookPath func(string) (string, error), passthrough func(string, []string, io.Reader, io.Writer, io.Writer) (int, error)) Deps {
	return Deps{
		Stdin: os.Stdin, Stdout: os.Stdout, Stderr: os.Stderr,
		Getenv: os.Getenv, Getwd: os.Getwd, Self: self,
		LookPython: func() (string, error) { return LookPythonEnv(os.Getenv, lookPath) },
		Passthrough: passthrough,
		Daemon:      Real{},
	}
}
