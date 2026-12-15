package sandbox

import (
	"context"
	"io"
	"net"
	"net/http"
	"strings"
	"sync"
	"time"

	"github.com/pkg/errors"
)

// BlockedBody is the response body returned when the proxy blocks a request, used for testing and diagnostics.
const BlockedBody = "blocked by envd sandbox proxy"

// AllowlistProxy is a per-instance HTTP proxy that permits only requests to the instance's app host
// while blocking internal /__ endpoints so the browser cannot reach the internet or envd-only routes.
type AllowlistProxy struct {
	allowed  string
	listener net.Listener
	server   *http.Server
	client   *http.Client
	once     sync.Once
}

// StartAllowlistProxy starts the proxy on a random port on 127.0.0.1; allowedHost is formatted like "127.0.0.1:18001".
func StartAllowlistProxy(allowedHost string) (*AllowlistProxy, error) {
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, errors.Wrap(err, "listen proxy")
	}
	p := &AllowlistProxy{
		allowed:  allowedHost,
		listener: lis,
		client: &http.Client{
			// Connect directly to the app without inheriting host proxy environment variables.
			Transport: &http.Transport{Proxy: nil, MaxIdleConnsPerHost: 16, IdleConnTimeout: 30 * time.Second},
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
	p.server = &http.Server{Handler: p, ReadHeaderTimeout: 10 * time.Second}
	go func() { _ = p.server.Serve(lis) }()
	return p, nil
}

// Addr returns the listening address of the proxy.
func (p *AllowlistProxy) Addr() string {
	return p.listener.Addr().String()
}

// Close shuts down the proxy; safe to call repeatedly.
func (p *AllowlistProxy) Close() error {
	var err error
	p.once.Do(func() {
		ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
		defer cancel()
		err = p.server.Shutdown(ctx)
		p.client.CloseIdleConnections()
	})
	return err
}

func (p *AllowlistProxy) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	// The browser only accesses HTTP apps; reject all CONNECT (HTTPS tunnel) requests.
	if r.Method == http.MethodConnect || r.URL.Host != p.allowed || strings.HasPrefix(r.URL.Path, "/__") {
		http.Error(w, BlockedBody, http.StatusForbidden)
		return
	}
	out := r.Clone(r.Context())
	out.RequestURI = ""
	removeHopHeaders(out.Header)
	resp, err := p.client.Do(out)
	if err != nil {
		http.Error(w, "upstream error", http.StatusBadGateway)
		return
	}
	defer resp.Body.Close()
	removeHopHeaders(resp.Header)
	for k, vs := range resp.Header {
		for _, v := range vs {
			w.Header().Add(k, v)
		}
	}
	w.WriteHeader(resp.StatusCode)
	_, _ = io.Copy(w, resp.Body)
}

func removeHopHeaders(h http.Header) {
	for _, k := range []string{
		"Connection", "Proxy-Connection", "Keep-Alive", "Proxy-Authenticate",
		"Proxy-Authorization", "Te", "Trailer", "Transfer-Encoding", "Upgrade",
	} {
		h.Del(k)
	}
}
