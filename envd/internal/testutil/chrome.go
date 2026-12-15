// Package testutil provides shared helpers for tests.
package testutil

import (
	"testing"

	"github.com/liuyiyanq/ReflexArc/envd/internal/chromepath"
)

// ChromePath returns a usable Chromium binary, skipping the test if ENVD_CHROME is unset and no local binary is found.
// On CI, browser tests only run when ENVD_CHROME is explicitly set to avoid flakiness from sandbox permissions.
func ChromePath(t testing.TB) string {
	t.Helper()
	p := chromepath.Find()
	if p == "" || (isCI() && p != envChrome()) {
		t.Skip("Chromium not found; set ENVD_CHROME to run")
	}
	return p
}
