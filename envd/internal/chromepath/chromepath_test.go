package chromepath

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func Test_playwrightChrome(t *testing.T) {
	home := t.TempDir()
	linux := filepath.Join(home, ".cache/ms-playwright/chromium-1255/chrome-linux64/chrome")
	require.NoError(t, os.MkdirAll(filepath.Dir(linux), 0o755))
	require.NoError(t, os.WriteFile(linux, nil, 0o755))

	tests := []struct {
		name string
		goos string
		want string
	}{
		{name: "linux 找到 Playwright 缓存", goos: "linux", want: linux},
		{name: "macOS 缓存不存在", goos: "darwin", want: ""},
		{name: "不支持的系统", goos: "windows", want: ""},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			assert.Equal(t, tt.want, playwrightChrome(home, tt.goos))
		})
	}
}
