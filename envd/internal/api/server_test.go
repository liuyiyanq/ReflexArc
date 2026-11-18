package api

import (
	"context"
	"net"
	"testing"

	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
	"google.golang.org/grpc"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/credentials/insecure"
	"google.golang.org/grpc/status"
	"google.golang.org/grpc/test/bufconn"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
)

func TestServer_Reset(t *testing.T) {
	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer()
	envv1.RegisterEnvServiceServer(srv, NewServer())
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	conn, err := grpc.NewClient("passthrough:///bufnet",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return lis.DialContext(ctx) }),
		grpc.WithTransportCredentials(insecure.NewCredentials()))
	require.NoError(t, err)
	t.Cleanup(func() { _ = conn.Close() })

	tests := []struct {
		name     string
		req      *envv1.ResetRequest
		wantCode codes.Code
	}{
		{name: "未实现时返回 Unimplemented", req: &envv1.ResetRequest{TaskId: "shop.demo.001", Seed: 1}, wantCode: codes.Unimplemented},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := envv1.NewEnvServiceClient(conn).Reset(context.Background(), tt.req)
			assert.Equal(t, tt.wantCode, status.Code(err))
		})
	}
}
