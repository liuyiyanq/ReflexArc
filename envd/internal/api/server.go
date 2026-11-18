// Package api 实现 envd 的 gRPC handler.
package api

import (
	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
)

// Server 实现 envv1.EnvServiceServer；尚未实现的 RPC 返回 Unimplemented.
type Server struct {
	envv1.UnimplementedEnvServiceServer
}

// NewServer 创建 Server.
func NewServer() *Server {
	return &Server{}
}
