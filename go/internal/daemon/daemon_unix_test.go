//go:build !windows

package daemon

import (
	"errors"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"testing"
)

func TestEnsurePrivateDir(t *testing.T) {
	dir := filepath.Join(t.TempDir(), "gs")
	if err := ensurePrivateDir(dir, os.Getuid()); err != nil {
		t.Fatal(err)
	}
	if err := os.Chmod(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := ensurePrivateDir(dir, os.Getuid()); err == nil {
		t.Fatal("expected unsafe permissions to be rejected")
	}
}

func TestLockExclusiveAndStaleCleanup(t *testing.T) {
	dir := t.TempDir()
	l1, err := acquireLock(dir)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := acquireLock(dir); !errors.Is(err, ErrAlreadyRunning) {
		t.Fatalf("second acquire should fail with ErrAlreadyRunning, got %v", err)
	}
	l1.release()

	// stale lock: pid of a process that has exited
	c := exec.Command(os.Args[0], "-test.run=NONE")
	if err := c.Run(); err != nil {
		t.Fatal(err)
	}
	dead := c.ProcessState.Pid()
	if err := os.WriteFile(filepath.Join(dir, "daemon.lock"), []byte(strconv.Itoa(dead)+"\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	l2, err := acquireLock(dir)
	if err != nil {
		t.Fatalf("stale lock should be reclaimed: %v", err)
	}
	l2.release()
}
