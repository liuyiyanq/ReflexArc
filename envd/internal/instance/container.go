package instance

import (
	"bytes"
	"context"
	"net/http"
	"os/exec"
	"strings"
	"time"

	"github.com/pkg/errors"
)

// AppSpec 描述一类 App 容器.
type AppSpec struct {
	Image string
	// Network 是 App 容器要加入的 docker 网络，MySQL / Redis 在这个网络里
	Network string
	// DatabaseURL 是带 %s 占位符（实例库名）的 SQLAlchemy 连接串，如 mysql+pymysql://root:pw@mysql:3306/%s
	DatabaseURL string
	// RedisURL 是带 %d 占位符（db 编号）的连接串，如 redis://redis:6379/%d
	RedisURL string
	// Port 是容器内监听的端口
	Port string
	// Cmd 非空时不用 Docker，直接起进程（见 Process）；{port} 替换成本机空闲端口
	Cmd []string
	// Dir 是进程的工作目录
	Dir string
}

// Container 是一个运行中的 App 容器.
type Container struct {
	Name string
	// URL 是宿主机访问 App 的地址，如 http://127.0.0.1:55012
	URL string
}

// Docker 通过 docker CLI 管理 App 容器；DOCKER_HOST 从环境变量继承（colima 的 socket）.
type Docker struct {
	Bin string
}

// Start 启动容器，把端口映射到宿主机 127.0.0.1 的随机端口，并等到健康检查通过.
func (d Docker) Start(ctx context.Context, name string, spec AppSpec, env map[string]string) (*Container, error) {
	_, _ = d.run(ctx, "rm", "-f", name)
	args := []string{"run", "-d", "--name", name, "--network", spec.Network, "-p", "127.0.0.1::" + spec.Port}
	for k, v := range env {
		args = append(args, "-e", k+"="+v)
	}
	args = append(args, spec.Image)
	if _, err := d.run(ctx, args...); err != nil {
		return nil, errors.Wrapf(err, "docker run %s", name)
	}
	out, err := d.run(ctx, "port", name, spec.Port+"/tcp")
	if err != nil {
		_ = d.Stop(context.WithoutCancel(ctx), name)
		return nil, errors.Wrapf(err, "docker port %s", name)
	}
	addr := strings.TrimSpace(strings.Split(out, "\n")[0])
	c := &Container{Name: name, URL: "http://" + addr}
	if err := waitHealthy(ctx, c.URL+"/__health"); err != nil {
		_ = d.Stop(context.WithoutCancel(ctx), name)
		return nil, errors.Wrapf(err, "app %s not healthy", name)
	}
	return c, nil
}

// Stop 删除容器.
func (d Docker) Stop(ctx context.Context, name string) error {
	_, err := d.run(ctx, "rm", "-f", name)
	return err
}

func (d Docker) run(ctx context.Context, args ...string) (string, error) {
	bin := d.Bin
	if bin == "" {
		bin = "docker"
	}
	cmd := exec.CommandContext(ctx, bin, args...)
	var stdout, stderr bytes.Buffer
	cmd.Stdout, cmd.Stderr = &stdout, &stderr
	if err := cmd.Run(); err != nil {
		return "", errors.Wrapf(err, "%s: %s", strings.Join(args[:1], " "), strings.TrimSpace(stderr.String()))
	}
	return stdout.String(), nil
}

func waitHealthy(ctx context.Context, url string) error {
	client := &http.Client{Timeout: 2 * time.Second, Transport: &http.Transport{Proxy: nil}}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	for {
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
		if err != nil {
			return err
		}
		if resp, err := client.Do(req); err == nil {
			_ = resp.Body.Close()
			if resp.StatusCode == http.StatusOK {
				return nil
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(200 * time.Millisecond):
		}
	}
}
