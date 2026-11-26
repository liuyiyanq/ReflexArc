// Package instance 把 App 容器、实例库、Redis db 和沙箱浏览器组装成池里的一个环境实例.
package instance

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"strings"
	"time"

	"github.com/pkg/errors"

	"github.com/liuyiyanq/ReflexArc/envd/internal/pool"
	"github.com/liuyiyanq/ReflexArc/envd/internal/reset"
	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
)

// MaxRedisDB 是可分配给实例的 Redis db 编号的默认上限（dev 环境的 Redis 开了 64 个 db，留出 0 和高位给测试）.
const MaxRedisDB = 60

// Env 是一个就绪的环境实例，存放在 pool.Slot.Data 里.
type Env struct {
	Inst    reset.Instance
	App     *Container
	Browser *sandbox.Browser
	// ResetMs 是最近一次状态重置的耗时，供指标使用
	ResetMs float64
}

// Config 是一类实例（一个池）的参数.
type Config struct {
	Pool   string
	App    AppSpec
	Launch sandbox.LaunchConfig
	// Now 是 fixture 的冻结时间，回收时用它和 seed 0 做默认重置
	Now time.Time
	// RedisDBBase 是本池 Redis db 编号的起点，本池占用 RedisDBBase+1..RedisDBBase+MaxSize，不同池不能重叠
	RedisDBBase int
	// MaxRedisDB 是 Redis db 编号上限，0 表示用 MaxRedisDB 常量
	MaxRedisDB int
}

// Backend 实现 pool.Backend.
type Backend struct {
	cfg      Config
	resetter *reset.Resetter
	runner   Runner
	// OnReset 在每次状态重置完成后回调，参数是耗时
	OnReset func(d time.Duration)
}

// NewBackend 创建一个池的后端.
func NewBackend(cfg Config, resetter *reset.Resetter, runner Runner) (*Backend, error) {
	if resetter == nil {
		return nil, errors.New("resetter is nil")
	}
	if runner == nil {
		return nil, errors.New("runner is nil")
	}
	return &Backend{cfg: cfg, resetter: resetter, runner: runner}, nil
}

// Create 建实例库、起 App（容器或进程）、重置状态、拉起浏览器并做就绪检查.
func (b *Backend) Create(ctx context.Context, s *pool.Slot) error {
	redisDB := b.cfg.RedisDBBase + s.Index
	maxDB := b.cfg.MaxRedisDB
	if maxDB == 0 {
		maxDB = MaxRedisDB
	}
	if redisDB > maxDB {
		return errors.Errorf("redis db %d exceeds limit %d", redisDB, maxDB)
	}
	token, err := randomToken()
	if err != nil {
		return err
	}
	env := &Env{Inst: reset.Instance{
		Schema:     fmt.Sprintf("env_%s_%d", sanitize(b.cfg.Pool), s.ID),
		RedisDB:    redisDB,
		ResetToken: token,
	}}
	s.Data = env
	if err := b.resetter.Prepare(ctx, env.Inst); err != nil {
		return err
	}
	c, err := b.runner.Start(ctx, b.containerName(s), b.cfg.App, map[string]string{
		"DATABASE_URL": fmt.Sprintf(b.cfg.App.DatabaseURL, env.Inst.Schema),
		"REDIS_URL":    fmt.Sprintf(b.cfg.App.RedisURL, env.Inst.RedisDB),
		"RESET_TOKEN":  token,
	})
	if err != nil {
		return err
	}
	env.App = c
	env.Inst.AppURL = c.URL
	return b.refresh(ctx, env)
}

// Recycle 关掉旧浏览器，重置数据并拉起新浏览器.
func (b *Backend) Recycle(ctx context.Context, s *pool.Slot) error {
	env, ok := s.Data.(*Env)
	if !ok || env.App == nil {
		return errors.New("slot has no env")
	}
	if env.Browser != nil {
		if err := env.Browser.Close(); err != nil {
			return errors.Wrap(err, "close browser")
		}
		env.Browser = nil
	}
	return b.refresh(ctx, env)
}

// Destroy 释放浏览器、容器和实例库.
func (b *Backend) Destroy(ctx context.Context, s *pool.Slot) error {
	env, ok := s.Data.(*Env)
	if !ok {
		return nil
	}
	var firstErr error
	if env.Browser != nil {
		firstErr = env.Browser.Close()
	}
	if err := b.runner.Stop(ctx, b.containerName(s)); err != nil && firstErr == nil {
		firstErr = err
	}
	if err := b.resetter.Drop(ctx, env.Inst); err != nil && firstErr == nil {
		firstErr = err
	}
	return firstErr
}

func (b *Backend) refresh(ctx context.Context, env *Env) error {
	start := time.Now()
	if _, err := b.resetter.Reset(ctx, env.Inst, 0, b.cfg.Now); err != nil {
		return err
	}
	br, err := sandbox.Launch(ctx, b.cfg.Launch, strings.TrimPrefix(env.App.URL, "http://"))
	if err != nil {
		return err
	}
	env.Browser = br
	if err := b.resetter.Ready(ctx, env.Inst, cdpHTTP(br.CDPURL)); err != nil {
		return err
	}
	d := time.Since(start)
	env.ResetMs = float64(d.Milliseconds())
	if b.OnReset != nil {
		b.OnReset(d)
	}
	return nil
}

func (b *Backend) containerName(s *pool.Slot) string {
	return fmt.Sprintf("reflexarc-env-%s-%d", sanitize(b.cfg.Pool), s.ID)
}

// cdpHTTP 把 ws://127.0.0.1:port/devtools/... 转成 http://127.0.0.1:port.
func cdpHTTP(ws string) string {
	rest := strings.TrimPrefix(ws, "ws://")
	host, _, _ := strings.Cut(rest, "/")
	return "http://" + host
}

func sanitize(s string) string {
	return strings.Map(func(r rune) rune {
		if r >= 'a' && r <= 'z' || r >= '0' && r <= '9' {
			return r
		}
		return '_'
	}, strings.ToLower(s))
}

func randomToken() (string, error) {
	b := make([]byte, 16)
	if _, err := rand.Read(b); err != nil {
		return "", errors.Wrap(err, "random token")
	}
	return hex.EncodeToString(b), nil
}
