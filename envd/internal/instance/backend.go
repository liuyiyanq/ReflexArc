// Package instance assembles an app container, database schema, Redis DB, and sandboxed browser into a pooled environment instance.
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

// MaxRedisDB is the default upper bound on Redis DB indices assignable to instances (dev Redis exposes 64 DBs, reserving 0 and high indices for tests).
const MaxRedisDB = 60

// Env is a ready environment instance stored in pool.Slot.Data.
type Env struct {
	Inst    reset.Instance
	App     *Container
	Browser *sandbox.Browser
	// ResetMs is the duration of the most recent state reset, used for metrics.
	ResetMs float64
}

// Config configures one class of instances (a single pool).
type Config struct {
	Pool   string
	App    AppSpec
	Launch sandbox.LaunchConfig
	// Now is the frozen timestamp for the fixture, used with seed 0 for default resets during recycling.
	Now time.Time
	// RedisDBBase is the Redis DB index offset for independent pools. Shared pools use global slot indices and leave this zero.
	RedisDBBase int
	// MaxRedisDB is the upper bound on Redis DB indices; 0 falls back to the MaxRedisDB constant.
	MaxRedisDB int
}

// Backend implements pool.Backend.
type Backend struct {
	cfg      Config
	resetter *reset.Resetter
	runner   Runner
	// OnReset is invoked after each completed state reset with its duration.
	OnReset func(d time.Duration)
}

// NewBackend creates a pool backend.
func NewBackend(cfg Config, resetter *reset.Resetter, runner Runner) (*Backend, error) {
	if resetter == nil {
		return nil, errors.New("resetter is nil")
	}
	if runner == nil {
		return nil, errors.New("runner is nil")
	}
	return &Backend{cfg: cfg, resetter: resetter, runner: runner}, nil
}

// Create provisions the instance schema, starts the app (container or process), resets state, launches the browser, and checks readiness.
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

// Recycle closes the old browser, resets state, and launches a fresh browser.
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

// Destroy tears down the browser, app container/process, and instance schema.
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

// cdpHTTP converts ws://127.0.0.1:port/devtools/... to http://127.0.0.1:port.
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
