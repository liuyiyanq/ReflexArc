// Package testutil 放测试共用的辅助函数.
package testutil

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
)

// ChromePath 优先读 ENVD_CHROME；macOS 上退回 Playwright 缓存里的 Chrome for Testing；都没有就跳过测试.
func ChromePath(t testing.TB) string {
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
