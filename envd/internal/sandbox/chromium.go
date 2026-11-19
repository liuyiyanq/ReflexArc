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

// LaunchConfig 描述沙箱 Chromium 的固定启动参数.
type LaunchConfig struct {
	// ChromePath 是 Chromium 可执行文件路径
	ChromePath string
	// TemplateProfile 是模板 user-data-dir，每次启动复制一份；为空表示全新 profile
	TemplateProfile string
	// WorkDir 存放每个实例的 user-data-dir
	WorkDir  string
	Width    int
	Height   int
	TimeZone string
	Lang     string
	Headless bool
	// NoSandbox 关掉 Chromium 的进程沙箱；以 root 运行时 Chromium 不加它就拒绝启动（GPU 机器上 envd 以 root 运行）
	NoSandbox bool
}

// DefaultLaunchConfig 返回与观测规格一致的默认参数.
func DefaultLaunchConfig(chromePath, workDir string) LaunchConfig {
	return LaunchConfig{
		ChromePath: chromePath,
		WorkDir:    workDir,
		Width:      1280,
		Height:     800,
		TimeZone:   "Asia/Shanghai",
		Lang:       "zh-CN",
		Headless:   true,
		NoSandbox:  os.Geteuid() == 0,
	}
}

// Browser 是一个运行中的沙箱 Chromium 进程组.
type Browser struct {
	// CDPURL 是浏览器级的 DevTools WebSocket 地址
	CDPURL  string
	PGID    int
	DataDir string

	cmd   *exec.Cmd
	proxy *AllowlistProxy
	done  chan struct{}
	once  sync.Once
	err   error
}

// Launch 为 appHost 拉起一个独立的 Chromium：独立 user-data-dir、独立进程组，出网只能经白名单代理到 appHost.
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

// Close 杀掉整个进程组（含渲染、GPU 等子进程），关闭代理并删除 user-data-dir；可重复调用.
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

// Done 在浏览器主进程退出后关闭.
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
		// macOS 上 --lang 不影响 navigator.language，headless 下用 accept-lang 固定
		"--accept-lang=" + cfg.Lang,
		"--proxy-server=http://" + proxyAddr,
		// 去掉 Chromium 对 localhost 的默认直连，让本机地址也必须经过代理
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
		// headless 的虚拟屏幕默认只有 800 高，窗口会被压扁；给足屏幕再按内容区定尺寸
		args = append(args, "--headless=new", "--screen-info={1920x1200}")
	}
	if cfg.NoSandbox {
		args = append(args, "--no-sandbox")
	}
	return append(args, "about:blank")
}

// filterEnv 去掉宿主机的代理环境变量，避免它们绕过白名单代理.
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

// waitDevTools 读取 Chromium 写在 user-data-dir 里的 DevToolsActivePort，拼出 CDP 地址.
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
