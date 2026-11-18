package sandbox

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	"github.com/chromedp/chromedp/remote"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// chromePath 优先读 ENVD_CHROME；macOS 上退回 Playwright 缓存里的 Chrome for Testing.
func chromePath(t *testing.T) string {
	t.Helper()
	if p := os.Getenv("ENVD_CHROME"); p != "" {
		return p
	}
	if runtime.GOOS == "darwin" {
		home, _ := os.UserHomeDir()
		matches, _ := filepath.Glob(filepath.Join(home, "Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64",
			"Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing"))
		if len(matches) > 0 {
			return matches[len(matches)-1]
		}
	}
	t.Skip("未找到 Chromium，设置 ENVD_CHROME 后再跑")
	return ""
}

// leftoverProcesses 统计命令行里带有 dataDir 的进程数.
func leftoverProcesses(t *testing.T, dataDir string) int {
	t.Helper()
	out, err := exec.Command("ps", "-axo", "command").Output()
	require.NoError(t, err)
	n := 0
	for _, line := range strings.Split(string(out), "\n") {
		if strings.Contains(line, dataDir) {
			n++
		}
	}
	return n
}

func TestLaunch(t *testing.T) {
	cfg := DefaultLaunchConfig(chromePath(t), t.TempDir())
	app := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, "<title>shop</title><p>ok</p>")
	}))
	t.Cleanup(app.Close)
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, "<title>other</title>")
	}))
	t.Cleanup(other.Close)

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	t.Cleanup(cancel)
	b, err := Launch(ctx, cfg, strings.TrimPrefix(app.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = b.Close() })

	allocCtx, cancelAlloc := remote.NewAllocator(ctx, b.CDPURL)
	t.Cleanup(cancelAlloc)
	tabCtx, cancelTab := chromedp.NewContext(allocCtx)
	t.Cleanup(cancelTab)

	tests := []struct {
		name string
		url  string
		want string
	}{
		{name: "能访问 App", url: app.URL + "/", want: "ok"},
		{name: "白名单外的地址被拦截", url: other.URL + "/", want: BlockedBody},
		{name: "外网被拦截", url: "http://example.com/", want: BlockedBody},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			// 被拦截时 Chromium 可能直接报导航错误（如 HTTPS 升级后的 CONNECT 被拒），也算拦截成功
			if err := chromedp.Do(tabCtx, chromedp.Navigate(tt.url)); err != nil {
				assert.Equal(t, BlockedBody, tt.want, "导航失败：%v", err)
				return
			}
			body, err := chromedp.Run(tabCtx, chromedp.Text("body"))
			require.NoError(t, err)
			assert.Contains(t, body, tt.want)
		})
	}

	t.Run("时区、语言和窗口大小固定", func(t *testing.T) {
		got, err := chromedp.Run(tabCtx, chromedp.Evaluate[[]any](
			`[Intl.DateTimeFormat().resolvedOptions().timeZone, navigator.language, window.innerWidth]`))
		require.NoError(t, err)
		assert.Equal(t, []any{"Asia/Shanghai", "zh-CN", float64(1280)}, got)
	})

	dataDir := b.DataDir
	require.NoError(t, b.Close())
	assert.Equal(t, 0, leftoverProcesses(t, dataDir))
	assert.NoDirExists(t, dataDir)
}

// TestLaunch_Cycles 反复启动、回收，检查没有残留进程；ENVD_LONG=1 时跑满 100 次.
func TestLaunch_Cycles(t *testing.T) {
	cfg := DefaultLaunchConfig(chromePath(t), t.TempDir())
	n := 3
	if os.Getenv("ENVD_LONG") == "1" {
		n = 100
	}
	for i := 0; i < n; i++ {
		b, err := Launch(context.Background(), cfg, "127.0.0.1:1")
		require.NoError(t, err)
		require.NoError(t, b.Close())
		require.Equal(t, 0, leftoverProcesses(t, b.DataDir), "第 %d 次回收后有残留进程", i)
	}
	entries, err := os.ReadDir(cfg.WorkDir)
	require.NoError(t, err)
	assert.Empty(t, entries)
}
