package instance

import (
	"context"
	"net/http"
	"os/exec"
	"testing"
	"time"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// healthServer 是一个只回答 /__health 的 Python 小服务，端口取命令行参数，顺带回显 APP_ENV.
const healthServer = `
import http.server, os, sys
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path == "/__health"
        self.send_response(200 if ok else 404)
        self.end_headers()
        self.wfile.write(os.environ.get("APP_ENV", "").encode())
    def log_message(self, *a):
        pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
`

func TestProcess_StartStop(t *testing.T) {
	py, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("没有 python3")
	}
	tests := []struct {
		name    string
		cmd     []string
		wantErr bool
	}{
		{name: "健康检查通过", cmd: []string{py, "-c", healthServer, "{port}"}},
		{name: "命令为空", cmd: nil, wantErr: true},
		{name: "进程起来就退出", cmd: []string{py, "-c", "import sys; sys.exit(1)"}, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			p := NewProcess()
			ctx, cancel := context.WithTimeout(context.Background(), 40*time.Second)
			t.Cleanup(cancel)
			c, err := p.Start(ctx, "app", AppSpec{Cmd: tt.cmd}, map[string]string{"APP_ENV": "x"})
			assert.Equal(t, tt.wantErr, err != nil)
			if tt.wantErr {
				return
			}
			resp, err := http.Get(c.URL + "/__health")
			require.NoError(t, err)
			_ = resp.Body.Close()
			assert.Equal(t, http.StatusOK, resp.StatusCode)

			require.NoError(t, p.Stop(ctx, "app"))
			_, err = http.Get(c.URL + "/__health")
			assert.Error(t, err, "停止后端口应该已经关闭")
			assert.NoError(t, p.Stop(ctx, "app"), "重复停止不报错")
		})
	}
}
