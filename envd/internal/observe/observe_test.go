package observe

import (
	"bytes"
	"context"
	"fmt"
	"image/png"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/testutil"
)

func newSite(t *testing.T) *httptest.Server {
	t.Helper()
	page := func(name string) http.HandlerFunc {
		return func(w http.ResponseWriter, _ *http.Request) {
			b, err := os.ReadFile("testdata/" + name)
			require.NoError(t, err)
			w.Header().Set("Content-Type", "text/html; charset=utf-8")
			_, _ = w.Write(b)
		}
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/features", page("features.html"))
	mux.HandleFunc("/plain", page("plain.html"))
	mux.HandleFunc("/inner", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, "<button>Submit Approval</button>")
	})
	mux.HandleFunc("/many", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		var b strings.Builder
		b.WriteString("<title>Many Buttons</title>")
		for i := 0; i < 600; i++ {
			fmt.Fprintf(&b, "<button>Action button %d</button>", i)
		}
		_, _ = io.WriteString(w, b.String())
	})
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv
}

func TestObserver_Observe(t *testing.T) {
	site := newSite(t)
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	t.Cleanup(cancel)
	b, err := sandbox.Launch(ctx, sandbox.DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir()),
		strings.TrimPrefix(site.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = b.Close() })
	tab, cancelTab, err := sandbox.AttachPage(ctx, b.CDPURL)
	require.NoError(t, err)
	t.Cleanup(cancelTab)

	tests := []struct {
		name         string
		path         string
		wantTitle    string
		wantFeatures Features
		wantAX       []string
	}{
		{
			name:         "iframe, Canvas, and Shadow DOM",
			path:         "/features",
			wantTitle:    "Feature Test Page",
			wantFeatures: Features{HasIframe: true, HasCanvas: true, ShadowRootCount: 2, InteractiveCount: 4},
			wantAX: []string{
				`heading "Approval Panel"`, `link "Order List"`, `textbox "Keyword" value="blue"`,
				`checkbox "Unshipped only" [checked]`, `button "Search"`, `button "Closed Shadow Button"`, `button "Submit Approval"`,
			},
		},
		{
			name:         "plain page",
			path:         "/plain",
			wantTitle:    "Plain Page",
			wantFeatures: Features{},
			wantAX:       []string{`StaticText "Just a line of text"`},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			require.NoError(t, chromedp.Do(tab, chromedp.Navigate(site.URL+tt.path)))
			r, err := Default().Observe(ctx, tab)
			require.NoError(t, err)

			assert.Equal(t, site.URL+tt.path, r.URL)
			assert.Equal(t, tt.wantTitle, r.Title)
			t.Logf("AX tree outline:\n%s", r.AXTree)
			assert.Equal(t, tt.wantFeatures, r.Features)
			for _, want := range tt.wantAX {
				assert.Contains(t, r.AXTree, want)
			}

			img, err := png.Decode(bytes.NewReader(r.Screenshot))
			require.NoError(t, err)
			assert.Equal(t, 768, img.Bounds().Dx())
			assert.Equal(t, 480, img.Bounds().Dy())
			assert.Equal(t, 768, r.ScreenshotWidth)
			assert.Equal(t, 480, r.ScreenshotHeight)
			assert.InDelta(t, 1280.0/768, r.ScreenshotScale, 1e-9)
		})
	}

	t.Run("AX tree outline stays within token budget", func(t *testing.T) {
		require.NoError(t, chromedp.Do(tab, chromedp.Navigate(site.URL+"/many")))
		r, err := Default().Observe(ctx, tab)
		require.NoError(t, err)
		assert.LessOrEqual(t, estimateTokens(r.AXTree), 1000)
		assert.True(t, strings.HasSuffix(r.AXTree, "... (truncated)\n"))
		assert.Equal(t, 600, r.Features.InteractiveCount)
	})
}
