// Package main 是 envd 环境服务的入口.
package main

import (
	"context"
	"flag"
	"log/slog"
	"net"
	"os"
	"os/signal"
	"syscall"

	"google.golang.org/grpc"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
	"github.com/liuyiyanq/ReflexArc/envd/internal/api"
)

func main() {
	addr := flag.String("addr", "127.0.0.1:50051", "gRPC 监听地址")
	flag.Parse()

	if err := run(*addr); err != nil {
		slog.Error("envd exited", "err", err)
		os.Exit(1)
	}
}

func run(addr string) error {
	lis, err := net.Listen("tcp", addr)
	if err != nil {
		return err
	}
	srv := grpc.NewServer()
	envv1.RegisterEnvServiceServer(srv, api.NewServer())

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()
	go func() {
		<-ctx.Done()
		srv.GracefulStop()
	}()

	slog.Info("envd listening", "addr", lis.Addr().String())
	return srv.Serve(lis)
}
