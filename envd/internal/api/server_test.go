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
	"github.com/liuyiyanq/ReflexArc/envd/internal/verify"
)

func TestServer_Errors(t *testing.T) {
	lis := bufconn.Listen(1 << 20)
	srv := grpc.NewServer()
	envv1.RegisterEnvServiceServer(srv, NewServer(Deps{
		Tasks: map[string]*verify.Task{"shop.demo.x": {ID: "shop.demo.x", Fixture: "tpl_missing"}},
	}))
	go func() { _ = srv.Serve(lis) }()
	t.Cleanup(srv.Stop)

	conn, err := grpc.NewClient("passthrough:///bufnet",
		grpc.WithContextDialer(func(ctx context.Context, _ string) (net.Conn, error) { return lis.DialContext(ctx) }),
		grpc.WithTransportCredentials(insecure.NewCredentials()))
	require.NoError(t, err)
	t.Cleanup(func() { _ = conn.Close() })
	c := envv1.NewEnvServiceClient(conn)
	ctx := context.Background()

	tests := []struct {
		name     string
		call     func() error
		wantCode codes.Code
	}{
		{name: "unknown task", call: func() error {
			_, err := c.Reset(ctx, &envv1.ResetRequest{TaskId: "nope"})
			return err
		}, wantCode: codes.NotFound},
		{name: "no pool for task fixture", call: func() error {
			_, err := c.Reset(ctx, &envv1.ResetRequest{TaskId: "shop.demo.x"})
			return err
		}, wantCode: codes.FailedPrecondition},
		{name: "Observe on unknown env", call: func() error {
			_, err := c.Observe(ctx, &envv1.ObserveRequest{EnvId: "x"})
			return err
		}, wantCode: codes.NotFound},
		{name: "Step on unknown env", call: func() error {
			_, err := c.Step(ctx, &envv1.StepRequest{EnvId: "x"})
			return err
		}, wantCode: codes.NotFound},
		{name: "Release on unknown env", call: func() error {
			_, err := c.Release(ctx, &envv1.ReleaseRequest{EnvId: "x"})
			return err
		}, wantCode: codes.NotFound},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			assert.Equal(t, tt.wantCode, status.Code(tt.call()))
		})
	}
}
