package cli

import (
	"bytes"
	"context"
	"errors"
	"io"
	"strings"
	"testing"

	"gitscribe/internal/daemon"
	"gitscribe/internal/protocol"
)

type fakeDaemon struct{ running bool }

func (f fakeDaemon) Run(context.Context, daemon.Options) error { return nil }
func (f fakeDaemon) Start(string) error                        { return nil }
func (f fakeDaemon) Stop(context.Context) error                { return nil }
func (f fakeDaemon) Status(context.Context) (daemon.StatusInfo, error) {
	if !f.running {
		return daemon.StatusInfo{}, errors.New("down")
	}
	return daemon.StatusInfo{PID: 1, Repos: []string{"/r"}}, nil
}
func (f fakeDaemon) Running() bool { return f.running }
func (f fakeDaemon) RunJob(context.Context, protocol.RunParams) (protocol.RunResult, error) {
	return protocol.RunResult{ExitCode: 3, Stdout: "out\n"}, nil
}

// deps builds Deps where starting Python (the only way to start a worker) fails the test.
func deps(t *testing.T, allowPython bool) (Deps, *bytes.Buffer, *bytes.Buffer, *[][]string) {
	t.Helper()
	var out, errb bytes.Buffer
	var calls [][]string
	d := Deps{
		Stdin: strings.NewReader(""), Stdout: &out, Stderr: &errb,
		Getenv: func(string) string { return "" },
		Getwd:  func() (string, error) { return "/repo", nil },
		Self:   "/bin/gitscribe",
		LookPython: func() (string, error) {
			if !allowPython {
				t.Fatal("AI-free command tried to resolve/start Python")
			}
			return "/usr/bin/python3", nil
		},
		Passthrough: func(py string, args []string, _ io.Reader, _, _ io.Writer) (int, error) {
			if !allowPython {
				t.Fatal("AI-free command spawned the Python CLI/worker")
			}
			calls = append(calls, args)
			return 7, nil
		},
		Daemon: fakeDaemon{},
	}
	return d, &out, &errb, &calls
}

func TestGoNativeCommandsNeverSpawnPython(t *testing.T) {
	for _, args := range [][]string{{"front-door-version"}, {"daemon", "status"}, {"daemon", "stop"}} {
		d, _, _, _ := deps(t, false)
		_ = Run(args, d) // t.Fatal inside deps fails the test if Python is touched
	}
}

func TestFrontDoorVersion(t *testing.T) {
	d, out, _, _ := deps(t, false)
	if code := Run([]string{"front-door-version"}, d); code != 0 || !strings.Contains(out.String(), "protocol 1") {
		t.Fatalf("code=%d out=%q", code, out.String())
	}
}

func TestPassthroughForwardsArgsVerbatimAndPropagatesExitCode(t *testing.T) {
	d, _, _, calls := deps(t, true)
	if code := Run([]string{"verify", "--pre-push", "--json"}, d); code != 7 {
		t.Fatalf("exit code not propagated: %d", code)
	}
	got := strings.Join((*calls)[0], " ")
	if got != "verify --pre-push --json" {
		t.Fatalf("args mangled: %q", got)
	}
}

func TestPythonVersionFlagIsNotShadowed(t *testing.T) {
	d, _, _, calls := deps(t, true)
	Run([]string{"--version"}, d)
	if len(*calls) != 1 || (*calls)[0][0] != "--version" {
		t.Fatal("--version must reach the Python CLI")
	}
}

func TestMissingPythonIsReported(t *testing.T) {
	d, _, errb, _ := deps(t, true)
	d.LookPython = func() (string, error) { return "", errors.New("nope") }
	if code := Run([]string{"index"}, d); code != 127 || !strings.Contains(errb.String(), "nope") {
		t.Fatalf("code=%d err=%q", code, errb.String())
	}
}

func TestViaDaemonPrintsOutputAndExitCode(t *testing.T) {
	d, out, _, _ := deps(t, false)
	if code := Run([]string{"--via-daemon", "lint"}, d); code != 3 || out.String() != "out\n" {
		t.Fatalf("code=%d out=%q", code, out.String())
	}
}

func TestLookPythonEnvPrefersOverride(t *testing.T) {
	get := func(k string) string {
		if k == "GITSCRIBE_PYTHON" {
			return "/custom/py"
		}
		return ""
	}
	p, err := LookPythonEnv(get, func(string) (string, error) { return "", errors.New("unused") })
	if err != nil || p != "/custom/py" {
		t.Fatalf("p=%q err=%v", p, err)
	}
}
