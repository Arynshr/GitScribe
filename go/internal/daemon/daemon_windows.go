//go:build windows

package daemon

import (
	"context"

	"gitscribe/internal/protocol"
)

func Run(ctx context.Context, opts Options) error { return ErrUnsupported }

func Status(ctx context.Context) (StatusInfo, error) { return StatusInfo{}, ErrUnsupported }

func Stop(ctx context.Context) error { return ErrUnsupported }

func Start(self string) error { return ErrUnsupported }

func Running() bool { return false }

func RunJob(ctx context.Context, p protocol.RunParams) (protocol.RunResult, error) {
	return protocol.RunResult{}, ErrUnsupported
}
