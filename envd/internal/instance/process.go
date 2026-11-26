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

// Runner 起停 App：Docker 起容器，Process 直接起进程.
type Runner interface {
	Start(ctx context.Context, name string, spec AppSpec, env map[string]string) (*Container, error)
	Stop(ctx context.Context, name string) error
}

// Process 把 App 作为本机进程启动，用在跑不了 Docker 的机器上（如没有特权的容器实例）.
// 命令里的 {port} 替换成本机空闲端口；进程放在独立进程组里，停止时整组结束.
type Process struct {
	mu    sync.Mutex
	procs map[string]*proc
}

type proc struct {
	cmd *exec.Cmd
	// done 在进程退出后关闭；只有一个 goroutine 调 Wait
	done chan struct{}
}

// NewProcess 创建进程方式的 Runner.
func NewProcess() *Process {
	return &Process{procs: map[string]*proc{}}
}

// Start 启动进程并等到健康检查通过；进程的生命周期不跟随 ctx.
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
	cmd := exec.Command(args[0], args[1:]...) //nolint:gosec // 命令来自 envd 配置文件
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
	// 进程提前退出时不必等满健康检查的超时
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

// Stop 结束进程组；没有这个进程时什么也不做.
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
