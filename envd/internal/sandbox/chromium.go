package sandbox

import (
	"bufio"
	"context"
	"fmt"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/pkg/errors"
)

// LaunchConfig defines fixed launch parameters for sandboxed Chromium.
type LaunchConfig struct {
	// ChromePath is the path to the Chromium executable.
	ChromePath string
	// TemplateProfile is a template user-data-dir copied on each launch; empty starts a fresh profile.
	TemplateProfile string
	// WorkDir stores per-instance user-data-dir directories.
	WorkDir  string
	Width    int
	Height   int
	TimeZone string
	Lang     string
	Headless bool
	// NoSandbox disables Chromium's process sandbox; required when running as root (e.g., on GPU machines).
	NoSandbox bool
}

// DefaultLaunchConfig returns defaults matching the observation spec.
func DefaultLaunchConfig(chromePath, workDir string) LaunchConfig {
	return LaunchConfig{
		ChromePath: chromePath,
		WorkDir:    workDir,
		Width:      1280,
		Height:     800,
		TimeZone:   "Asia/Shanghai",
		Lang:       "en-US",
		Headless:   true,
		NoSandbox:  os.Geteuid() == 0,
	}
}

// Browser represents a running sandboxed Chromium process group.
type Browser struct {
	// CDPURL is the browser-level DevTools WebSocket URL.
	CDPURL  string
	PGID    int
	DataDir string

	cmd   *exec.Cmd
	proxy *AllowlistProxy
	done  chan struct{}
	once  sync.Once
	err   error
}

// Launch starts an isolated Chromium for appHost with its own user-data-dir, process group, and allowlist proxy restricting egress to appHost.
func Launch(ctx context.Context, cfg LaunchConfig, appHost string) (*Browser, error) {
	if err := os.MkdirAll(cfg.WorkDir, 0o755); err != nil {
		return nil, errors.Wrap(err, "create work dir")
	}
	dataDir, err := os.MkdirTemp(cfg.WorkDir, "chrome-")
	if err != nil {
		return nil, errors.Wrap(err, "create user data dir")
	}
	if cfg.TemplateProfile != "" {
		if err := copyDir(cfg.TemplateProfile, dataDir); err != nil {
			_ = os.RemoveAll(dataDir)
			return nil, errors.Wrap(err, "copy template profile")
		}
	}
	proxy, err := StartAllowlistProxy(appHost)
	if err != nil {
		_ = os.RemoveAll(dataDir)
		return nil, err
	}

	cmd := exec.Command(cfg.ChromePath, chromeArgs(cfg, dataDir, proxy.Addr())...)
	cmd.Env = append(filterEnv(os.Environ()), "TZ="+cfg.TimeZone, "LANG="+cfg.Lang+".UTF-8", "LANGUAGE="+cfg.Lang)
	cmd.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	if err := cmd.Start(); err != nil {
		_ = proxy.Close()
		_ = os.RemoveAll(dataDir)
		return nil, errors.Wrap(err, "start chromium")
	}
	b := &Browser{PGID: cmd.Process.Pid, DataDir: dataDir, cmd: cmd, proxy: proxy, done: make(chan struct{})}
	go func() {
		b.err = cmd.Wait()
		close(b.done)
	}()

	b.CDPURL, err = waitDevTools(ctx, dataDir, b.done)
	if err != nil {
		_ = b.Close()
		return nil, err
	}
	if err := fitViewport(ctx, b.CDPURL, cfg.Width, cfg.Height); err != nil {
		_ = b.Close()
		return nil, err
	}
	return b, nil
}

// Close kills the entire process group (including renderer and GPU children), shuts down the proxy, and removes user-data-dir; safe to call repeatedly.
func (b *Browser) Close() error {
	var err error
	b.once.Do(func() {
		_ = syscall.Kill(-b.PGID, syscall.SIGKILL)
		select {
		case <-b.done:
		case <-time.After(5 * time.Second):
			err = errors.Errorf("chromium pgid %d not reaped", b.PGID)
		}
		_ = b.proxy.Close()
		if rmErr := os.RemoveAll(b.DataDir); rmErr != nil && err == nil {
			err = errors.Wrap(rmErr, "remove user data dir")
		}
	})
	return err
}

// Done closes once the main browser process exits.
func (b *Browser) Done() <-chan struct{} {
	return b.done
}

func chromeArgs(cfg LaunchConfig, dataDir, proxyAddr string) []string {
	args := []string{
		"--user-data-dir=" + dataDir,
		"--remote-debugging-address=127.0.0.1",
		"--remote-debugging-port=0",
		fmt.Sprintf("--window-size=%d,%d", cfg.Width, cfg.Height),
		"--lang=" + cfg.Lang,
		// On macOS --lang does not affect navigator.language; pin it via --accept-lang in headless mode.
		"--accept-lang=" + cfg.Lang,
		"--proxy-server=http://" + proxyAddr,
		// Disable Chromium's default direct connection to localhost so local addresses also go through the proxy.
		"--proxy-bypass-list=<-loopback>",
		"--no-first-run",
		"--no-default-browser-check",
		"--disable-background-networking",
		"--disable-component-update",
		"--disable-sync",
		"--disable-extensions",
		"--disable-default-apps",
		"--disable-features=Translate,OptimizationHints,MediaRouter",
		"--metrics-recording-only",
		"--password-store=basic",
		"--use-mock-keychain",
		"--mute-audio",
		"--hide-scrollbars",
		"--force-device-scale-factor=1",
	}
	if cfg.Headless {
		// Headless virtual screen defaults to 800px height which squashes the window; allocate a larger screen and resize to fit the viewport.
		args = append(args, "--headless=new", "--screen-info={1920x1200}")
	}
	if cfg.NoSandbox {
		args = append(args, "--no-sandbox")
	}
	return append(args, "about:blank")
}

// filterEnv strips host proxy and locale env vars so they cannot bypass the allowlist proxy or override sandbox settings.
func filterEnv(env []string) []string {
	out := env[:0:0]
	for _, kv := range env {
		k := strings.ToUpper(strings.SplitN(kv, "=", 2)[0])
		if k == "HTTP_PROXY" || k == "HTTPS_PROXY" || k == "ALL_PROXY" || k == "NO_PROXY" || k == "TZ" ||
			k == "LANG" || k == "LANGUAGE" {
			continue
		}
		out = append(out, kv)
	}
	return out
}

// waitDevTools reads DevToolsActivePort written by Chromium in user-data-dir and constructs the CDP URL.
func waitDevTools(ctx context.Context, dataDir string, done <-chan struct{}) (string, error) {
	path := filepath.Join(dataDir, "DevToolsActivePort")
	ctx, cancel := context.WithTimeout(ctx, 15*time.Second)
	defer cancel()
	tick := time.NewTicker(50 * time.Millisecond)
	defer tick.Stop()
	for {
		if f, err := os.Open(path); err == nil {
			sc := bufio.NewScanner(f)
			var lines []string
			for sc.Scan() {
				lines = append(lines, strings.TrimSpace(sc.Text()))
			}
			_ = f.Close()
			if sc.Err() == nil && len(lines) >= 2 && lines[0] != "" && lines[1] != "" {
				return fmt.Sprintf("ws://127.0.0.1:%s%s", lines[0], lines[1]), nil
			}
		}
		select {
		case <-ctx.Done():
			return "", errors.Wrap(ctx.Err(), "wait DevToolsActivePort")
		case <-done:
			return "", errors.New("chromium exited before devtools was ready")
		case <-tick.C:
		}
	}
}

func copyDir(src, dst string) error {
	return filepath.WalkDir(src, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, err := filepath.Rel(src, path)
		if err != nil {
			return err
		}
		target := filepath.Join(dst, rel)
		if d.IsDir() {
			return os.MkdirAll(target, 0o755)
		}
		if !d.Type().IsRegular() {
			return nil
		}
		data, err := os.ReadFile(path)
		if err != nil {
			return err
		}
		return os.WriteFile(target, data, 0o644)
	})
}
