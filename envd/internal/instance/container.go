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

// AppSpec describes how to run an app container or process.
type AppSpec struct {
	Image string
	// Network is the Docker network the app container joins, where MySQL and Redis live.
	Network string
	// DatabaseURL is a SQLAlchemy DSN with a %s placeholder for the instance schema, e.g. mysql+pymysql://root:pw@mysql:3306/%s.
	DatabaseURL string
	// RedisURL is a Redis URL with a %d placeholder for the DB index, e.g. redis://redis:6379/%d.
	RedisURL string
	// Port is the port listened to inside the container.
	Port string
	// When Cmd is non-empty, launch the app directly as a local process (see Process) instead of Docker; {port} is replaced with a free local port.
	Cmd []string
	// Dir is the working directory for the local process.
	Dir string
}

// Container represents a running app container or process.
type Container struct {
	Name string
	// URL is the host-reachable address of the app, e.g. http://127.0.0.1:55012.
	URL string
}

// Docker manages app containers via the docker CLI; DOCKER_HOST is inherited from the environment (e.g. Colima socket).
type Docker struct {
	Bin string
}

// Start launches the container, binds its port to a random port on 127.0.0.1, and waits for the health check to pass.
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

// Stop removes the container.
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
