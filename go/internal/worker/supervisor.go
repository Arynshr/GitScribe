// Package worker supervises the Python worker process: lazy spawn, version
// handshake, health check, restart after failure, cancel propagation, stderr
// to a log file. One Supervisor owns one worker; calls are serialized.
package worker

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"

	"gitscribe/internal/protocol"
)

// WorkerCode is what `python -c` runs to start the worker.
const WorkerCode = "from gitscribe.worker import serve; raise SystemExit(serve())"

// baseEnvKeys is the minimal environment inherited by the worker. Credentials
// are NOT inherited: they arrive per `run` request (security.md section 11).
var baseEnvKeys = []string{
	"PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL",
	"VIRTUAL_ENV", "PYTHONPATH", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME",
}

// ErrProtocolMismatch is returned when the worker speaks another protocol version.
var ErrProtocolMismatch = errors.New("worker protocol version mismatch")

// Config configures a Supervisor.
type Config struct {
	PythonPath   string
	Cwd          string           // repo root: the worker's state paths derive from its cwd (ADR 0005)
	LogPath      string           // worker stderr destination; "" discards
	StartTimeout time.Duration    // handshake bound; default 30s
	Command      func() *exec.Cmd // test override; must not start the process
}

// Supervisor manages one worker process.
type Supervisor struct {
	cfg Config

	mu     sync.Mutex
	cmd    *exec.Cmd
	stdin  io.WriteCloser
	lines  chan []byte // stdout lines from the current worker
	nextID int64
	logf   *os.File
	spawns int
}

// New returns a Supervisor; nothing is started until the first Call.
func New(cfg Config) *Supervisor {
	if cfg.StartTimeout == 0 {
		cfg.StartTimeout = 30 * time.Second
	}
	return &Supervisor{cfg: cfg}
}

// Running reports whether a worker process is currently alive.
func (s *Supervisor) Running() bool {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.cmd != nil
}

// Spawns returns how many worker processes this supervisor has started.
func (s *Supervisor) Spawns() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.spawns
}

func baseEnv() []string {
	var env []string
	for _, k := range baseEnvKeys {
		if v, ok := os.LookupEnv(k); ok {
			env = append(env, k+"="+v)
		}
	}
	return env
}

func (s *Supervisor) command() *exec.Cmd {
	if s.cfg.Command != nil {
		return s.cfg.Command()
	}
	c := exec.Command(s.cfg.PythonPath, "-c", WorkerCode)
	c.Env = baseEnv()
	return c
}

// startLocked spawns the worker and performs the handshake. Caller holds s.mu.
func (s *Supervisor) startLocked(ctx context.Context) error {
	cmd := s.command()
	cmd.Dir = s.cfg.Cwd
	stdin, err := cmd.StdinPipe()
	if err != nil {
		return err
	}
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return err
	}
	if s.cfg.LogPath != "" {
		f, ferr := os.OpenFile(s.cfg.LogPath, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
		if ferr != nil {
			return ferr
		}
		s.logf = f
		cmd.Stderr = f
	}
	if err := cmd.Start(); err != nil {
		if s.logf != nil {
			_ = s.logf.Close()
			s.logf = nil
		}
		return fmt.Errorf("start worker: %w", err)
	}
	s.cmd, s.stdin, s.spawns = cmd, stdin, s.spawns+1
	s.lines = make(chan []byte, 8)
	go func(ch chan []byte) {
		sc := protocol.NewScanner(stdout)
		for sc.Scan() {
			ch <- append([]byte(nil), sc.Bytes()...)
		}
		close(ch)
	}(s.lines)

	hctx, cancel := context.WithTimeout(ctx, s.cfg.StartTimeout)
	defer cancel()
	var hs protocol.HandshakeResult
	if err := s.roundTripLocked(hctx, "handshake", protocol.HandshakeParams{Protocol: protocol.Version}, &hs); err != nil {
		s.killLocked()
		var rpc *protocol.RPCError
		if errors.As(err, &rpc) {
			return fmt.Errorf("%w: %s", ErrProtocolMismatch, rpc.Message)
		}
		return fmt.Errorf("worker handshake: %w", err)
	}
	if hs.Protocol != protocol.Version {
		s.killLocked()
		return ErrProtocolMismatch
	}
	return nil
}

// killLocked terminates the worker; the next call restarts it.
func (s *Supervisor) killLocked() {
	if s.cmd == nil {
		return
	}
	_ = s.stdin.Close()
	if s.cmd.Process != nil {
		_ = s.cmd.Process.Kill()
	}
	_ = s.cmd.Wait()
	if s.logf != nil {
		_ = s.logf.Close()
		s.logf = nil
	}
	s.cmd, s.stdin, s.lines = nil, nil, nil
}

// roundTripLocked sends one request and waits for its response. A context
// cancellation kills the worker (cancel propagation) and returns ctx.Err().
func (s *Supervisor) roundTripLocked(ctx context.Context, method string, params, out any) error {
	s.nextID++
	id := s.nextID
	if err := protocol.Write(s.stdin, protocol.NewRequest(id, method, params)); err != nil {
		return fmt.Errorf("write to worker: %w", err)
	}
	select {
	case <-ctx.Done():
		s.killLocked()
		return ctx.Err()
	case line, ok := <-s.lines:
		if !ok {
			return errors.New("worker exited")
		}
		var resp protocol.Response
		if err := json.Unmarshal(line, &resp); err != nil {
			return fmt.Errorf("bad worker response: %w", err)
		}
		if resp.ID == nil || *resp.ID != id {
			return errors.New("worker response id mismatch")
		}
		if resp.Error != nil {
			return resp.Error
		}
		if out != nil && len(resp.Result) > 0 {
			return json.Unmarshal(resp.Result, out)
		}
		return nil
	}
}

// Call sends `method` to the worker, spawning it lazily. Transport failures
// (worker died, bad framing) kill the worker so the next call restarts it;
// protocol errors (*protocol.RPCError) leave it running.
func (s *Supervisor) Call(ctx context.Context, method string, params, out any) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.cmd == nil {
		if err := s.startLocked(ctx); err != nil {
			return err
		}
	}
	err := s.roundTripLocked(ctx, method, params, out)
	var rpc *protocol.RPCError
	if err != nil && !errors.As(err, &rpc) && s.cmd != nil {
		s.killLocked()
	}
	return err
}

// Health pings the worker (spawning it if needed).
func (s *Supervisor) Health(ctx context.Context) error {
	var pong string
	if err := s.Call(ctx, "ping", nil, &pong); err != nil {
		return err
	}
	if pong != "pong" {
		return fmt.Errorf("unexpected ping reply %q", pong)
	}
	return nil
}

// Close asks the worker to exit, then kills it after a short grace period.
func (s *Supervisor) Close() error {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.cmd == nil {
		return nil
	}
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	_ = s.roundTripLocked(ctx, "shutdown", nil, nil)
	s.killLocked()
	return nil
}

// ForwardEnv returns the allowlisted credential variables present in the
// caller's environment, for per-request injection (never argv, never disk).
func ForwardEnv() map[string]string {
	out := map[string]string{}
	for _, k := range []string{"API_KEY", "GITHUB_TOKEN", "GH_TOKEN", "GITSCRIBE_CONFIG"} {
		if v, ok := os.LookupEnv(k); ok && strings.TrimSpace(v) != "" {
			out[k] = v
		}
	}
	return out
}
