// Package chromepath locates an available local Chromium binary.
package chromepath

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
)

// Find searches ENVD_CHROME, Playwright's cached Chromium, and common system Chromium binaries in order, returning an empty string if none is found.
func Find() string {
	if p := os.Getenv("ENVD_CHROME"); p != "" {
		return p
	}
	home, _ := os.UserHomeDir()
	if p := playwrightChrome(home, runtime.GOOS); p != "" {
		return p
	}
	for _, name := range []string{"google-chrome", "chromium", "chromium-browser"} {
		if p, err := exec.LookPath(name); err == nil {
			return p
		}
	}
	return ""
}

// playwrightChrome returns the highest-versioned Chromium in Playwright's cache, or an empty string if none exists.
func playwrightChrome(home, goos string) string {
	pattern := map[string]string{
		"darwin": "Library/Caches/ms-playwright/chromium-*/chrome-mac-arm64/" +
			"Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
		"linux": ".cache/ms-playwright/chromium-*/chrome-linux64/chrome",
	}[goos]
	if pattern == "" {
		return ""
	}
	matches, _ := filepath.Glob(filepath.Join(home, pattern))
	if len(matches) == 0 {
		return ""
	}
	return matches[len(matches)-1]
}
