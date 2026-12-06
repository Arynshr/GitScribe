// Command gitscribe is the Go front door (experimental, ADR 0005). Build it as
// `gitscribe-go` while the Python console script of the same name exists.
package main

import (
	"errors"
	"io"
	"os"
	"os/exec"

	"gitscribe/internal/cli"
)

// pythonShim runs the unchanged Python CLI; argv[0] is presented as "gitscribe".
const pythonShim = `import sys; sys.argv[0] = "gitscribe"; from gitscribe.validation.cli import app; app()`

func passthrough(py string, args []string, in io.Reader, out, errw io.Writer) (int, error) {
	cmd := exec.Command(py, append([]string{"-c", pythonShim}, args...)...)
	cmd.Stdin, cmd.Stdout, cmd.Stderr = in, out, errw // *os.File values are inherited directly (TTY preserved)
	err := cmd.Run()
	var ee *exec.ExitError
	if errors.As(err, &ee) {
		return ee.ExitCode(), nil
	}
	return 0, err
}

func main() {
	self, err := os.Executable()
	if err != nil {
		self = os.Args[0]
	}
	os.Exit(cli.Run(os.Args[1:], cli.DefaultDeps(self, exec.LookPath, passthrough)))
}
