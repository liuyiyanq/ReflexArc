// Package main is the entry point for the envd environment daemon.
package main

import (
	"bytes"
	"context"
	"database/sql"
	"flag"
	"io"
	"log/slog"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	_ "github.com/go-sql-driver/mysql"
	"github.com/pkg/errors"
	"github.com/prometheus/client_golang/prometheus"
	"github.com/prometheus/client_golang/prometheus/collectors"
	"github.com/prometheus/client_golang/prometheus/promhttp"
	"github.com/redis/go-redis/v9"
	"golang.org/x/sync/errgroup"
	"google.golang.org/grpc"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
	"github.com/liuyiyanq/ReflexArc/envd/internal/api"
	"github.com/liuyiyanq/ReflexArc/envd/internal/chromepath"
	"github.com/liuyiyanq/ReflexArc/envd/internal/instance"
	"github.com/liuyiyanq/ReflexArc/envd/internal/pool"
	"github.com/liuyiyanq/ReflexArc/envd/internal/reset"
	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/verify"
)

func main() {
	cfgPath := flag.String("config", "configs/envd.dev.yaml", "path to config file")
	flag.Parse()
	// pkg/errors formats stack traces with %+v; keep only the single-line error message in logs.
	slog.SetDefault(slog.New(slog.NewTextHandler(os.Stderr, &slog.HandlerOptions{
		ReplaceAttr: func(_ []string, a slog.Attr) slog.Attr {
			if err, ok := a.Value.Any().(error); ok {
				return slog.String(a.Key, err.Error())
			}
			return a
		},
	})))

	if err := run(*cfgPath); err != nil {
		slog.Error("envd exited", "err", err)
		os.Exit(1)
	}
}

func run(cfgPath string) error {
	cfg, err := loadConfig(cfgPath)
	if err != nil {
		return err
	}
	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	db, err := sql.Open("mysql", cfg.MySQLDSN)
	if err != nil {
		return errors.Wrap(err, "open mysql")
	}
	defer db.Close()
	db.SetMaxOpenConns(64)
	// Recycle idle connections periodically to avoid picking up connections dropped by MySQL or the network.
	db.SetConnMaxIdleTime(30 * time.Second)
	db.SetConnMaxLifetime(5 * time.Minute)
	redisOpts := &redis.Options{Addr: cfg.RedisAddr}

	chrome := cfg.ChromePath
	if chrome == "" {
		chrome = chromepath.Find()
	}
	if chrome == "" {
		return errors.New("chromium not found; set chrome_path or ENVD_CHROME")
	}

	reg := prometheus.NewRegistry()
	reg.MustRegister(collectors.NewGoCollector(), collectors.NewProcessCollector(collectors.ProcessCollectorOpts{}))
	tasks := map[string]*verify.Task{}
	fixtures := map[string]*api.Fixture{}
	pools := map[string]*pool.Pool{}
	backends := map[string]*instance.Backend{}
	procs := instance.NewProcess()
	var group *pool.Group
	if cfg.PoolCapacity > 0 {
		group = pool.NewGroup(cfg.PoolCapacity)
	}
	for _, pc := range cfg.Pools {
		now, err := time.ParseInLocation("2006-01-02T15:04:05", pc.Now, time.Local)
		if err != nil {
			return errors.Wrapf(err, "pool %s: now", pc.Name)
		}
		ts, err := verify.LoadDir(pc.TasksDir)
		if err != nil {
			return errors.Wrapf(err, "pool %s: load tasks", pc.Name)
		}
		for id, t := range ts {
			if t.Fixture != pc.Fixture {
				return errors.Errorf("task %s uses fixture %s, pool %s serves %s", id, t.Fixture, pc.Name, pc.Fixture)
			}
			tasks[id] = t
		}
		resetter, err := reset.New(ctx, db, redisOpts, pc.Fixture)
		if err != nil {
			return errors.Wrapf(err, "pool %s", pc.Name)
		}
		backend, err := instance.NewBackend(instance.Config{
			Pool: pc.Name,
			App: instance.AppSpec{
				Image: pc.Image, Network: pc.Network, DatabaseURL: pc.DatabaseURL, RedisURL: pc.RedisURL, Port: pc.AppPort,
				Cmd: pc.AppCmd, Dir: pc.AppDir,
			},
			Launch:      sandbox.DefaultLaunchConfig(chrome, cfg.WorkDir),
			Now:         now,
			RedisDBBase: pc.RedisDBBase,
			MaxRedisDB:  cfg.MaxRedisDB,
		}, resetter, runnerFor(pc, procs))
		if err != nil {
			return err
		}
		p, err := pool.New(ctx, pool.Config{
			Group: group, Reserved: pc.Reserved,
			Name: pc.Name, MinIdle: pc.MinIdle, MaxSize: pc.MaxSize, LeaseTTL: cfg.LeaseTTL, MaxLease: cfg.MaxLease,
		}, backend)
		if err != nil {
			return errors.Wrapf(err, "pool %s", pc.Name)
		}
		defer func() {
			closeCtx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
			defer cancel()
			if err := p.Close(closeCtx); err != nil {
				slog.Error("close pool", "pool", pc.Name, "err", err)
			}
		}()
		pools[pc.Fixture] = p
		backends[pc.Fixture] = backend
		fixtures[pc.Fixture] = &api.Fixture{Pool: p, Resetter: resetter, Now: now}
		slog.Info("pool ready", "pool", pc.Name, "fixture", pc.Fixture, "tasks", len(ts))
	}
	metrics := api.NewMetrics(reg, pools)
	for fixture, b := range backends {
		b.OnReset = metrics.ResetObserver(fixture)
	}

	srv := grpc.NewServer(grpc.ChainUnaryInterceptor(metrics.UnaryInterceptor()))
	envv1.RegisterEnvServiceServer(srv, api.NewServer(api.Deps{
		Tasks: tasks, Fixtures: fixtures, DB: db, Redis: redisOpts, StepTimeout: cfg.StepTimeout, Metrics: metrics,
	}))
	lis, err := net.Listen("tcp", cfg.GRPCAddr)
	if err != nil {
		return errors.Wrap(err, "listen grpc")
	}
	mux := http.NewServeMux()
	mux.Handle("/metrics", promhttp.HandlerFor(reg, promhttp.HandlerOpts{}))
	metricsSrv := &http.Server{Addr: cfg.MetricsAddr, Handler: mux, ReadHeaderTimeout: 5 * time.Second}

	eg, ctx := errgroup.WithContext(ctx)
	eg.Go(func() error {
		slog.Info("envd listening", "grpc", lis.Addr().String(), "metrics", cfg.MetricsAddr)
		return srv.Serve(lis)
	})
	eg.Go(func() error {
		if err := metricsSrv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
			return err
		}
		return nil
	})
	eg.Go(func() error {
		<-ctx.Done()
		srv.GracefulStop()
		shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer cancel()
		return metricsSrv.Shutdown(shutdownCtx)
	})
	return eg.Wait()
}

func bytesReader(b []byte) io.Reader { return bytes.NewReader(b) }

// runnerFor chooses how to start the app based on pool config: run directly as a process if app_cmd is set, otherwise use Docker.
func runnerFor(pc PoolConfig, procs *instance.Process) instance.Runner {
	if len(pc.AppCmd) > 0 {
		return procs
	}
	return instance.Docker{}
}
