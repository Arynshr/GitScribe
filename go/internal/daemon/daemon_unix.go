//go:build !windows

package daemon

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"sort"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"gitscribe/internal/protocol"
	"gitscribe/internal/worker"
)

// ---- runtime dir and lock ----

// maxSockPath keeps us under the sockaddr_un limit (104 on macOS, 108 on Linux).
const maxSockPath = 100

func runtimeDir() (string, error) {
	uid := os.Getuid()
	var bases []string
	if x := os.Getenv("XDG_RUNTIME_DIR"); x != "" {
		bases = append(bases, x)
	}
	bases = append(bases, os.TempDir(), "/tmp")
	var lastErr error
	for _, b := range bases {
		dir := filepath.Join(b, fmt.Sprintf("gitscribe-%d", uid))
		if len(filepath.Join(dir, "daemon.sock")) > maxSockPath {
			continue
		}
		if err := ensurePrivateDir(dir, uid); err != nil {
			lastErr = err
			continue
		}
		return dir, nil
	}
	if lastErr == nil {
		lastErr = errors.New("no suitable runtime directory")
	}
	return "", lastErr
}

// ensurePrivateDir fails closed: the directory must be ours, plain and 0700.
func ensurePrivateDir(dir string, uid int) error {
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return err
	}
	fi, err := os.Lstat(dir)
	if err != nil {
		return err
	}
	if !fi.IsDir() || fi.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("%s is not a plain directory", dir)
	}
	st, ok := fi.Sys().(*syscall.Stat_t)
	if !ok || int(st.Uid) != uid {
		return fmt.Errorf("%s is not owned by the current user", dir)
	}
	if fi.Mode().Perm()&0o077 != 0 {
		return fmt.Errorf("%s has unsafe permissions %v", dir, fi.Mode().Perm())
	}
	return nil
}

type lockFile struct{ path string }

func pidAlive(pid int) bool {
	if pid <= 0 {
		return false
	}
	err := syscall.Kill(pid, 0)
	return err == nil || errors.Is(err, syscall.EPERM)
}

// acquireLock creates dir/daemon.lock exclusively, cleaning up a stale one
// (owner pid dead). A just-created empty lock is treated as live.
func acquireLock(dir string) (*lockFile, error) {
	path := filepath.Join(dir, "daemon.lock")
	for attempt := 0; attempt < 2; attempt++ {
		f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0o600)
		if err == nil {
			_, _ = fmt.Fprintf(f, "%d\n", os.Getpid())
			_ = f.Close()
			return &lockFile{path: path}, nil
		}
		if !errors.Is(err, os.ErrExist) {
			return nil, err
		}
		b, rerr := os.ReadFile(path)
		pid, perr := strconv.Atoi(strings.TrimSpace(string(b)))
		if rerr == nil && perr == nil && pidAlive(pid) {
			return nil, ErrAlreadyRunning
		}
		if perr != nil {
			if fi, serr := os.Stat(path); serr == nil && time.Since(fi.ModTime()) < 2*time.Second {
				return nil, ErrAlreadyRunning
			}
		}
		_ = os.Remove(path) // stale
	}
	return nil, ErrAlreadyRunning
}

func (l *lockFile) release() { _ = os.Remove(l.path) }

// ---- server ----

type server struct {
	dir    string
	opts   Options
	cancel context.CancelFunc
	start  time.Time
	active atomic.Int64
	last   atomic.Int64 // unix nanos of last activity

	mu   sync.Mutex
	sups map[string]*worker.Supervisor
}

type inRequest struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      int64           `json:"id"`
	Method  string          `json:"method"`
	Params  json.RawMessage `json:"params"`
}

// Run serves until ctx is cancelled, a `shutdown` request arrives, or the
// daemon has been idle for opts.IdleTimeout. It always cleans up its socket,
// lock and workers.
func Run(ctx context.Context, opts Options) error {
	dir, err := runtimeDir()
	if err != nil {
		return err
	}
	lk, err := acquireLock(dir)
	if err != nil {
		return err
	}
	defer lk.release()

	sock := filepath.Join(dir, "daemon.sock")
	_ = os.Remove(sock) // stale socket from a crashed daemon (we hold the lock)
	ln, err := net.Listen("unix", sock)
	if err != nil {
		return err
	}
	defer os.Remove(sock)
	_ = os.Chmod(sock, 0o600)

	ctx, cancel := context.WithCancel(ctx)
	defer cancel()
	s := &server{dir: dir, opts: opts, cancel: cancel, start: time.Now(), sups: map[string]*worker.Supervisor{}}
	s.last.Store(time.Now().UnixNano())

	go func() { <-ctx.Done(); _ = ln.Close() }()
	if opts.IdleTimeout > 0 {
		go s.watchIdle(ctx)
	}

	var wg sync.WaitGroup
	for {
		conn, aerr := ln.Accept()
		if aerr != nil {
			if ctx.Err() != nil {
				break
			}
			cancel()
			wg.Wait()
			s.closeAll()
			return aerr
		}
		wg.Add(1)
		go func() {
			defer wg.Done()
			s.serveConn(ctx, conn)
		}()
	}
	wg.Wait()
	s.closeAll()
	return nil
}

func (s *server) watchIdle(ctx context.Context) {
	t := time.NewTicker(5 * time.Second)
	defer t.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-t.C:
			idle := time.Since(time.Unix(0, s.last.Load()))
			if s.active.Load() == 0 && idle > s.opts.IdleTimeout {
				s.cancel()
				return
			}
		}
	}
}

func (s *server) closeAll() {
	s.mu.Lock()
	defer s.mu.Unlock()
	for _, sp := range s.sups {
		_ = sp.Close()
	}
}

func (s *server) supFor(repo string) *worker.Supervisor {
	s.mu.Lock()
	defer s.mu.Unlock()
	if sp, ok := s.sups[repo]; ok {
		return sp
	}
	logDir := filepath.Join(s.dir, "logs")
	_ = os.MkdirAll(logDir, 0o700)
	sum := sha256.Sum256([]byte(repo))
	sp := worker.New(worker.Config{
		PythonPath: s.opts.PythonPath,
		Cwd:        repo,
		LogPath:    filepath.Join(logDir, hex.EncodeToString(sum[:6])+".log"),
	})
	s.sups[repo] = sp
	return sp
}

func (s *server) repos() []string {
	s.mu.Lock()
	defer s.mu.Unlock()
	out := make([]string, 0, len(s.sups))
	for k := range s.sups {
		out = append(out, k)
	}
	sort.Strings(out)
	return out
}

func reply(conn net.Conn, id int64, result any, rpcErr *protocol.RPCError) {
	resp := protocol.Response{JSONRPC: "2.0", ID: &id, Error: rpcErr}
	if rpcErr == nil {
		b, err := json.Marshal(result)
		if err != nil {
			resp.Error = &protocol.RPCError{Code: -32603, Message: "internal error"}
		} else {
			resp.Result = b
		}
	}
	_ = protocol.Write(conn, resp)
}

// serveConn handles exactly one request per connection (simple, and lets a
// client disconnect be detected as EOF while a job runs).
func (s *server) serveConn(ctx context.Context, conn net.Conn) {
	defer conn.Close()
	s.active.Add(1)
	defer func() { s.active.Add(-1); s.last.Store(time.Now().UnixNano()) }()

	sc := protocol.NewScanner(conn)
	if !sc.Scan() {
		return
	}
	var req inRequest
	if err := json.Unmarshal(sc.Bytes(), &req); err != nil || req.JSONRPC != "2.0" {
		reply(conn, 0, nil, &protocol.RPCError{Code: -32600, Message: "invalid request"})
		return
	}
	switch req.Method {
	case "ping":
		reply(conn, req.ID, "pong", nil)
	case "status":
		reply(conn, req.ID, StatusInfo{
			PID: os.Getpid(), UptimeSec: int64(time.Since(s.start).Seconds()),
			Protocol: protocol.Version, Repos: s.repos(),
		}, nil)
	case "shutdown":
		reply(conn, req.ID, "bye", nil)
		s.cancel()
	case "run":
		s.runJob(ctx, conn, req)
	default:
		reply(conn, req.ID, nil, &protocol.RPCError{Code: -32601, Message: "unknown method: " + req.Method})
	}
}

func (s *server) runJob(ctx context.Context, conn net.Conn, req inRequest) {
	var p protocol.RunParams
	if err := json.Unmarshal(req.Params, &p); err != nil || len(p.Argv) == 0 {
		reply(conn, req.ID, nil, &protocol.RPCError{Code: -32602, Message: "argv required"})
		return
	}
	if !filepath.IsAbs(p.Cwd) {
		reply(conn, req.ID, nil, &protocol.RPCError{Code: -32602, Message: "cwd must be an absolute path"})
		return
	}
	repo := filepath.Clean(p.Cwd)
	if fi, err := os.Stat(repo); err != nil || !fi.IsDir() {
		reply(conn, req.ID, nil, &protocol.RPCError{Code: -32602, Message: "cwd is not a directory"})
		return
	}
	timeout := DefaultJobTimeout
	if p.TimeoutSec > 0 {
		timeout = time.Duration(p.TimeoutSec) * time.Second
	}
	jobCtx, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	// One request per connection: any read result means the client went away.
	go func() {
		var b [1]byte
		_, _ = conn.Read(b[:])
		cancel()
	}()

	var res protocol.RunResult
	if err := s.supFor(repo).Call(jobCtx, "run", p, &res); err != nil {
		var rpc *protocol.RPCError
		if errors.As(err, &rpc) {
			reply(conn, req.ID, nil, rpc)
			return
		}
		reply(conn, req.ID, nil, &protocol.RPCError{Code: -32000, Message: err.Error()})
		return
	}
	reply(conn, req.ID, res, nil)
}

// ---- client ----

func call(ctx context.Context, method string, params, out any) error {
	dir, err := runtimeDir()
	if err != nil {
		return err
	}
	var d net.Dialer
	conn, err := d.DialContext(ctx, "unix", filepath.Join(dir, "daemon.sock"))
	if err != nil {
		return err
	}
	defer conn.Close()
	stop := context.AfterFunc(ctx, func() { _ = conn.Close() })
	defer stop()

	if err := protocol.Write(conn, protocol.NewRequest(1, method, params)); err != nil {
		return err
	}
	sc := protocol.NewScanner(conn)
	if !sc.Scan() {
		if ctx.Err() != nil {
			return ctx.Err()
		}
		return io.ErrUnexpectedEOF
	}
	var resp protocol.Response
	if err := json.Unmarshal(sc.Bytes(), &resp); err != nil {
		return err
	}
	if resp.Error != nil {
		return resp.Error
	}
	if out != nil && len(resp.Result) > 0 {
		return json.Unmarshal(resp.Result, out)
	}
	return nil
}

// Running reports whether a daemon answers a ping.
func Running() bool {
	ctx, cancel := context.WithTimeout(context.Background(), 500*time.Millisecond)
	defer cancel()
	var pong string
	return call(ctx, "ping", nil, &pong) == nil && pong == "pong"
}

// Status returns the daemon's status.
func Status(ctx context.Context) (StatusInfo, error) {
	var st StatusInfo
	err := call(ctx, "status", nil, &st)
	return st, err
}

// Stop asks the daemon to shut down gracefully.
func Stop(ctx context.Context) error { return call(ctx, "shutdown", nil, nil) }

// RunJob executes a CLI invocation through the daemon.
func RunJob(ctx context.Context, p protocol.RunParams) (protocol.RunResult, error) {
	var res protocol.RunResult
	err := call(ctx, "run", p, &res)
	return res, err
}

// Start launches `self daemon run` detached and waits until it answers.
func Start(self string) error {
	if Running() {
		return nil
	}
	cmd := exec.Command(self, "daemon", "run")
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	if err := cmd.Start(); err != nil {
		return err
	}
	_ = cmd.Process.Release()
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if Running() {
			return nil
		}
		time.Sleep(50 * time.Millisecond)
	}
	return errors.New("daemon did not become ready within 5s")
}
