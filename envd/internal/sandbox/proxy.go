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

// BlockedBody 是代理拦截请求时返回的正文，测试和排查时据此识别.
const BlockedBody = "blocked by envd sandbox proxy"

// AllowlistProxy 是每个沙箱实例独占的 HTTP 代理：只放行到本实例 App 地址的请求，
// 并拦截 /__ 开头的内部接口，保证浏览器出不了网、也碰不到 envd 专用的接口.
type AllowlistProxy struct {
	allowed  string
	listener net.Listener
	server   *http.Server
	client   *http.Client
	once     sync.Once
}

// StartAllowlistProxy 在 127.0.0.1 的随机端口上启动代理；allowedHost 形如 "127.0.0.1:18001".
func StartAllowlistProxy(allowedHost string) (*AllowlistProxy, error) {
	lis, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, errors.Wrap(err, "listen proxy")
	}
	p := &AllowlistProxy{
		allowed:  allowedHost,
		listener: lis,
		client: &http.Client{
			// 直连 App，不能再走宿主机的代理环境变量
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

// Addr 返回代理监听地址.
func (p *AllowlistProxy) Addr() string {
	return p.listener.Addr().String()
}

// Close 关闭代理，可重复调用.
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
	// 浏览器只访问 http 的 App；CONNECT（https 隧道）一律拒绝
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
