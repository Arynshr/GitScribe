package worker

import (
	"bufio"
	"context"
	"encoding/json"
	"errors"
	"os"
	"os/exec"
	"testing"
	"time"

	"gitscribe/internal/protocol"
)

// TestHelperWorker is not a test: it is the fake worker, re-executed by the
// tests below with GO_WANT_HELPER_WORKER=1 (the standard os/exec test pattern).
func TestHelperWorker(t *testing.T) {
	if os.Getenv("GO_WANT_HELPER_WORKER") != "1" {
		return
	}
	proto := protocol.Version
	if os.Getenv("HELPER_PROTO") == "bad" {
		proto = 99
	}
	sc := bufio.NewScanner(os.Stdin)
	for sc.Scan() {
		var req struct {
			ID     int64  `json:"id"`
			Method string `json:"method"`
		}
		_ = json.Unmarshal(sc.Bytes(), &req)
		var result any
		switch req.Method {
		case "handshake":
			result = protocol.HandshakeResult{Protocol: proto, Gitscribe: "test", Python: "3", PID: os.Getpid()}
		case "ping":
			result = "pong"
		case "crash":
			os.Exit(3)
		case "hang":
			time.Sleep(time.Minute)
		case "shutdown":
			_ = protocol.Write(os.Stdout, map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": "bye"})
			os.Exit(0)
		default:
			_ = protocol.Write(os.Stdout, map[string]any{"jsonrpc": "2.0", "id": req.ID, "error": map[string]any{"code": -32601, "message": "unknown"}})
			continue
		}
		_ = protocol.Write(os.Stdout, map[string]any{"jsonrpc": "2.0", "id": req.ID, "result": result})
	}
	os.Exit(0)
}

func helperCfg(extraEnv ...string) Config {
	return Config{
		StartTimeout: 5 * time.Second,
		Command: func() *exec.Cmd {
			c := exec.Command(os.Args[0], "-test.run=TestHelperWorker")
			c.Env = append(os.Environ(), append([]string{"GO_WANT_HELPER_WORKER=1"}, extraEnv...)...)
			return c
		},
	}
}

func TestLazySpawn(t *testing.T) {
	s := New(helperCfg())
	if s.Running() || s.Spawns() != 0 {
		t.Fatal("must not spawn before first call")
	}
	if err := s.Health(context.Background()); err != nil {
		t.Fatal(err)
	}
	if !s.Running() || s.Spawns() != 1 {
		t.Fatalf("running=%v spawns=%d", s.Running(), s.Spawns())
	}
	_ = s.Close()
}

func TestProtocolMismatchFailsClosed(t *testing.T) {
	s := New(helperCfg("HELPER_PROTO=bad"))
	err := s.Health(context.Background())
	if !errors.Is(err, ErrProtocolMismatch) || s.Running() {
		t.Fatalf("err=%v running=%v", err, s.Running())
	}
}

func TestCrashThenRestart(t *testing.T) {
	s := New(helperCfg())
	defer s.Close()
	if err := s.Call(context.Background(), "crash", nil, nil); err == nil {
		t.Fatal("expected error from crashed worker")
	}
	if s.Running() {
		t.Fatal("dead worker must be cleared")
	}
	if err := s.Health(context.Background()); err != nil {
		t.Fatalf("restart failed: %v", err)
	}
	if s.Spawns() != 2 {
		t.Fatalf("spawns=%d, want 2", s.Spawns())
	}
}

func TestCancelKillsWorkerAndNextCallSucceeds(t *testing.T) {
	s := New(helperCfg())
	defer s.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 300*time.Millisecond)
	defer cancel()
	if err := s.Call(ctx, "hang", nil, nil); !errors.Is(err, context.DeadlineExceeded) {
		t.Fatalf("err=%v", err)
	}
	if s.Running() {
		t.Fatal("cancel must kill the worker")
	}
	if err := s.Health(context.Background()); err != nil {
		t.Fatalf("next job after kill failed: %v", err)
	}
}

func TestRPCErrorKeepsWorkerAlive(t *testing.T) {
	s := New(helperCfg())
	defer s.Close()
	err := s.Call(context.Background(), "nope", nil, nil)
	var rpc *protocol.RPCError
	if !errors.As(err, &rpc) || !s.Running() {
		t.Fatalf("err=%v running=%v", err, s.Running())
	}
}

func TestForwardEnvAllowlist(t *testing.T) {
	t.Setenv("API_KEY", "k")
	t.Setenv("SOME_OTHER_SECRET", "x")
	env := ForwardEnv()
	if env["API_KEY"] != "k" {
		t.Fatal("API_KEY should be forwarded")
	}
	if _, ok := env["SOME_OTHER_SECRET"]; ok {
		t.Fatal("non-allowlisted variables must not be forwarded")
	}
}
