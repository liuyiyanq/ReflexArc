package sandbox

import (
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

func TestAllowlistProxy_ServeHTTP(t *testing.T) {
	app := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_, _ = io.WriteString(w, "app:"+r.URL.Path)
	}))
	t.Cleanup(app.Close)
	other := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		_, _ = io.WriteString(w, "other")
	}))
	t.Cleanup(other.Close)

	p, err := StartAllowlistProxy(strings.TrimPrefix(app.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = p.Close() })
	proxyURL, _ := url.Parse("http://" + p.Addr())
	client := &http.Client{Transport: &http.Transport{Proxy: http.ProxyURL(proxyURL)}}

	tests := []struct {
		name       string
		url        string
		wantStatus int
		wantBody   string
	}{
		{name: "allow app host", url: app.URL + "/orders", wantStatus: 200, wantBody: "app:/orders"},
		{name: "block other host", url: other.URL + "/", wantStatus: 403, wantBody: BlockedBody},
		{name: "block internal endpoint", url: app.URL + "/__reset", wantStatus: 403, wantBody: BlockedBody},
		{name: "block external internet", url: "http://example.com/", wantStatus: 403, wantBody: BlockedBody},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			resp, err := client.Get(tt.url)
			require.NoError(t, err)
			defer resp.Body.Close()
			body, _ := io.ReadAll(resp.Body)
			assert.Equal(t, tt.wantStatus, resp.StatusCode)
			assert.Contains(t, string(body), tt.wantBody)
		})
	}

	t.Run("reject CONNECT tunnel", func(t *testing.T) {
		_, err := client.Get("https://example.com/")
		assert.Error(t, err)
	})
}
