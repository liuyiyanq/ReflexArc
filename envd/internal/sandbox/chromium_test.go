package sandbox

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"slices"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/liuyiyanq/ReflexArc/envd/internal/testutil"
)

// leftoverProcesses counts processes whose command line contains dataDir.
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
	cfg := DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir())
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

	tabCtx, cancelTab, err := AttachPage(ctx, b.CDPURL)
	require.NoError(t, err)
	t.Cleanup(cancelTab)

	tests := []struct {
		name string
		url  string
		want string
	}{
		{name: "can reach app", url: app.URL + "/", want: "ok"},
		{name: "non-allowlisted host blocked", url: other.URL + "/", want: BlockedBody},
		{name: "external internet blocked", url: "http://example.com/", want: BlockedBody},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			// Chromium may surface a direct navigation error when blocked (e.g., rejected CONNECT after HTTPS upgrade); treat that as blocked too.
			if err := chromedp.Do(tabCtx, chromedp.Navigate(tt.url)); err != nil {
				assert.Equal(t, BlockedBody, tt.want, "navigation failed: %v", err)
				return
			}
			body, err := chromedp.Run(tabCtx, chromedp.Text("body"))
			require.NoError(t, err)
			assert.Contains(t, body, tt.want)
		})
	}

	t.Run("fixed timezone, language, and viewport size", func(t *testing.T) {
		got, err := chromedp.Run(tabCtx, chromedp.Evaluate[[]any](
			`[Intl.DateTimeFormat().resolvedOptions().timeZone, navigator.language, window.innerWidth, window.innerHeight]`))
		require.NoError(t, err)
		assert.Equal(t, []any{"Asia/Shanghai", "en-US", float64(1280), float64(800)}, got)
	})

	dataDir := b.DataDir
	require.NoError(t, b.Close())
	assert.Equal(t, 0, leftoverProcesses(t, dataDir))
	assert.NoDirExists(t, dataDir)
}

// TestLaunch_Cycles repeatedly launches and closes Chromium, asserting no leftover processes; runs 100 cycles when ENVD_LONG=1.
func TestLaunch_Cycles(t *testing.T) {
	cfg := DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir())
	n := 3
	if os.Getenv("ENVD_LONG") == "1" {
		n = 100
	}
	for i := 0; i < n; i++ {
		b, err := Launch(context.Background(), cfg, "127.0.0.1:1")
		require.NoError(t, err)
		require.NoError(t, b.Close())
		require.Equal(t, 0, leftoverProcesses(t, b.DataDir), "leftover processes after cycle %d", i)
	}
	entries, err := os.ReadDir(cfg.WorkDir)
	require.NoError(t, err)
	assert.Empty(t, entries)
}

func Test_chromeArgs(t *testing.T) {
	tests := []struct {
		name          string
		headless      bool
		noSandbox     bool
		wantHeadless  bool
		wantNoSandbox bool
	}{
		{name: "default", headless: true, wantHeadless: true},
		{name: "no-sandbox as root", headless: true, noSandbox: true, wantHeadless: true, wantNoSandbox: true},
		{name: "headed", headless: false},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			cfg := DefaultLaunchConfig("chrome", t.TempDir())
			cfg.Headless, cfg.NoSandbox = tt.headless, tt.noSandbox
			args := chromeArgs(cfg, "/tmp/data", "127.0.0.1:1")
			assert.Equal(t, tt.wantHeadless, slices.Contains(args, "--headless=new"))
			assert.Equal(t, tt.wantNoSandbox, slices.Contains(args, "--no-sandbox"))
			assert.Equal(t, "about:blank", args[len(args)-1])
		})
	}
}
