// Package protocol defines the front door <-> worker contract (ADR 0005):
// newline-delimited JSON-RPC 2.0. Version mismatch fails closed.
package protocol

import (
	"bufio"
	"encoding/json"
	"fmt"
	"io"
)

// Version is bumped on any incompatible change; the worker must echo it.
const Version = 1

// MaxLine bounds a single protocol line (requests and responses).
const MaxLine = 32 * 1024 * 1024

// Request is a JSON-RPC 2.0 request.
type Request struct {
	JSONRPC string `json:"jsonrpc"`
	ID      int64  `json:"id"`
	Method  string `json:"method"`
	Params  any    `json:"params,omitempty"`
}

// RPCError is a JSON-RPC error object. It is a protocol-level failure, not a
// transport failure: the worker is still healthy after returning one.
type RPCError struct {
	Code    int    `json:"code"`
	Message string `json:"message"`
}

func (e *RPCError) Error() string { return fmt.Sprintf("rpc error %d: %s", e.Code, e.Message) }

// Response is a JSON-RPC 2.0 response. ID is nil for parse errors.
type Response struct {
	JSONRPC string          `json:"jsonrpc"`
	ID      *int64          `json:"id"`
	Result  json.RawMessage `json:"result,omitempty"`
	Error   *RPCError       `json:"error,omitempty"`
}

// RunParams is the `run` method's parameters.
type RunParams struct {
	Argv       []string          `json:"argv"`
	Cwd        string            `json:"cwd,omitempty"`
	Env        map[string]string `json:"env,omitempty"`
	TimeoutSec int               `json:"timeout_sec,omitempty"` // daemon-side bound; 0 = default
}

// RunResult is the `run` method's result.
type RunResult struct {
	ExitCode  int    `json:"exit_code"`
	Stdout    string `json:"stdout"`
	Stderr    string `json:"stderr"`
	Truncated bool   `json:"truncated"`
}

// HandshakeParams / HandshakeResult implement the version handshake.
type HandshakeParams struct {
	Protocol int `json:"protocol"`
}

type HandshakeResult struct {
	Protocol  int    `json:"protocol"`
	Gitscribe string `json:"gitscribe"`
	Python    string `json:"python"`
	PID       int    `json:"pid"`
}

// Write encodes v as one JSON line.
func Write(w io.Writer, v any) error {
	b, err := json.Marshal(v)
	if err != nil {
		return err
	}
	b = append(b, '\n')
	_, err = w.Write(b)
	return err
}

// NewScanner returns a line scanner bounded by MaxLine.
func NewScanner(r io.Reader) *bufio.Scanner {
	sc := bufio.NewScanner(r)
	sc.Buffer(make([]byte, 0, 64*1024), MaxLine)
	return sc
}

// NewRequest builds a request with the mandatory jsonrpc field.
func NewRequest(id int64, method string, params any) Request {
	return Request{JSONRPC: "2.0", ID: id, Method: method, Params: params}
}
