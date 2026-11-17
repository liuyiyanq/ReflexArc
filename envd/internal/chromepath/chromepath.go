// Package chromepath 查找本机可用的 Chromium.
package chromepath

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

// Find 依次查找 ENVD_CHROME、macOS 上 Playwright 缓存里的 Chrome for Testing、Linux 上常见的 Chromium，找不到返回空串.
func Find() string {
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
	for _, name := range []string{"google-chrome", "chromium", "chromium-browser"} {
		if p, err := exec.LookPath(name); err == nil {
			return p
		}
	}
	return ""
}
