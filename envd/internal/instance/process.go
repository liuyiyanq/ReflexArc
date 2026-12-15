package instance

import (
	"context"
	"net"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"sync"
	"syscall"

	"github.com/pkg/errors"
)

// Runner starts and stops an app: Docker runs containers, Process runs local processes.
type Runner interface {
	Start(ctx context.Context, name string, spec AppSpec, env map[string]string) (*Container, error)
	Stop(ctx context.Context, name string) error
}

// Process runs apps as local processes on hosts where Docker is unavailable (such as unprivileged container instances).
// Any {port} placeholder in Cmd is replaced with a free local port; each process runs in its own process group so Stop terminates the entire group.
type Process struct {
	mu    sync.Mutex
	procs map[string]*proc
}

type proc struct {
	cmd *exec.Cmd
	// done is closed after the process exits; only a single goroutine calls Wait.
	done chan struct{}
}

// NewProcess creates a process-based Runner.
func NewProcess() *Process {
	return &Process{procs: map[string]*proc{}}
}

// Start launches the process and waits for its health check to pass; process lifetime is not tied to ctx.
func (p *Process) Start(ctx context.Context, name string, spec AppSpec, env map[string]string) (*Container, error) {
	if len(spec.Cmd) == 0 {
		return nil, errors.New("app cmd is empty")
	}
	_ = p.Stop(ctx, name)
	port, err := freePort()
	if err != nil {
		return nil, err
	}
	args := make([]string, len(spec.Cmd))
	for i, a := range spec.Cmd {
		args[i] = strings.ReplaceAll(a, "{port}", strconv.Itoa(port))
	}
	cmd := exec.Command(args[0], args[1:]...) //nolint:gosec // command comes from the envd config file
	cmd.Dir = spec.Dir
	cmd.Env = os.Environ()
	for k, v := range env {
		cmd.Env = append(cmd.Env, k+"="+v)
	}
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		return nil, errors.Wrapf(err, "start %s", name)
	}
	pr := &proc{cmd: cmd, done: make(chan struct{})}
	// Cancel health polling early if the process exits prematurely.
	healthCtx, cancel := context.WithCancel(ctx)
	defer cancel()
	go func() {
		_ = cmd.Wait()
		close(pr.done)
		cancel()
	}()
	p.mu.Lock()
	p.procs[name] = pr
	p.mu.Unlock()
	c := &Container{Name: name, URL: "http://127.0.0.1:" + strconv.Itoa(port)}
	if err := waitHealthy(healthCtx, c.URL+"/__health"); err != nil {
		_ = p.Stop(context.WithoutCancel(ctx), name)
		return nil, errors.Wrapf(err, "app %s not healthy", name)
	}
	return c, nil
}

// Stop kills the process group; it is a no-op if no such process is running.
func (p *Process) Stop(_ context.Context, name string) error {
	p.mu.Lock()
	pr, ok := p.procs[name]
	delete(p.procs, name)
	p.mu.Unlock()
	if !ok {
		return nil
	}
	_ = syscall.Kill(-pr.cmd.Process.Pid, syscall.SIGKILL)
	<-pr.done
	return nil
}

func freePort() (int, error) {
	l, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return 0, errors.Wrap(err, "find free port")
	}
	defer l.Close()
	return l.Addr().(*net.TCPAddr).Port, nil
}
