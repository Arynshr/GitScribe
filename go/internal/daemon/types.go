// Package daemon is the optional per-user background service (ADR 0005):
// a unix socket in a private runtime dir, one worker per repo root, graceful
// shutdown. Experimental; unsupported on Windows in P4 (passthrough only).
package daemon

import (
	"errors"
	"time"
)

// ErrUnsupported is returned on platforms without daemon support.
var ErrUnsupported = errors.New("daemon is not supported on this platform in P4")

// ErrAlreadyRunning is returned when another live daemon owns the lock.
var ErrAlreadyRunning = errors.New("daemon already running")

// Options configures Run.
type Options struct {
	PythonPath  string
	IdleTimeout time.Duration // 0 disables idle shutdown
}

// StatusInfo is the daemon's `status` reply.
type StatusInfo struct {
	PID       int      `json:"pid"`
	UptimeSec int64    `json:"uptime_sec"`
	Protocol  int      `json:"protocol"`
	Repos     []string `json:"repos"`
}

// DefaultJobTimeout bounds a `run` job when the caller gives none.
const DefaultJobTimeout = 10 * time.Minute
