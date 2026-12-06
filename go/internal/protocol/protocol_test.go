package protocol

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"
)

func TestWriteIsOneLine(t *testing.T) {
	var buf bytes.Buffer
	if err := Write(&buf, NewRequest(7, "ping", nil)); err != nil {
		t.Fatal(err)
	}
	s := buf.String()
	if !strings.HasSuffix(s, "\n") || strings.Count(s, "\n") != 1 {
		t.Fatalf("want exactly one trailing newline, got %q", s)
	}
	var req Request
	if err := json.Unmarshal([]byte(s), &req); err != nil {
		t.Fatal(err)
	}
	if req.JSONRPC != "2.0" || req.ID != 7 || req.Method != "ping" {
		t.Fatalf("bad request: %+v", req)
	}
}

func TestResponseNullIDAndError(t *testing.T) {
	var r Response
	line := `{"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"parse error"}}`
	if err := json.Unmarshal([]byte(line), &r); err != nil {
		t.Fatal(err)
	}
	if r.ID != nil || r.Error == nil || r.Error.Code != -32700 {
		t.Fatalf("bad response: %+v", r)
	}
}
