// Package testutil 放测试共用的辅助函数.
package testutil

import (
	"testing"

	"github.com/liuyiyanq/ReflexArc/envd/internal/chromepath"
)

// ChromePath 返回可用的 Chromium；ENVD_CHROME 没设且本机找不到时跳过测试.
// CI 上即使装了 Chrome 也只在显式设置 ENVD_CHROME 时才跑浏览器测试，避免沙箱权限问题让 CI 不稳定.
func ChromePath(t testing.TB) string {
	t.Helper()
	p := chromepath.Find()
	if p == "" || (isCI() && p != envChrome()) {
		t.Skip("未找到 Chromium，设置 ENVD_CHROME 后再跑")
	}
	return p
}
