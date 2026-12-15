// Package api implements the envd gRPC handler, composing pools, observation, actions, and verification into EnvService.
package api

import (
	"context"
	"database/sql"
	"log/slog"
	"strings"
	"sync"
	"time"

	"github.com/pkg/errors"
	"github.com/redis/go-redis/v9"
	"google.golang.org/grpc/codes"
	"google.golang.org/grpc/status"
	"google.golang.org/protobuf/types/known/timestamppb"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
	"github.com/liuyiyanq/ReflexArc/envd/internal/action"
	"github.com/liuyiyanq/ReflexArc/envd/internal/instance"
	"github.com/liuyiyanq/ReflexArc/envd/internal/observe"
	"github.com/liuyiyanq/ReflexArc/envd/internal/pool"
	"github.com/liuyiyanq/ReflexArc/envd/internal/reset"
	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/verify"
)

// maxResetAttempts is the maximum number of instances Reset will try when encountering broken instances.
const maxResetAttempts = 3

// Fixture pairs a pool with its resetter and configuration.
type Fixture struct {
	Pool     *pool.Pool
	Resetter *reset.Resetter
	// Now is the frozen timestamp for the fixture.
	Now time.Time
}

// Deps holds dependencies for Server.
type Deps struct {
	// Tasks is keyed by task ID.
	Tasks map[string]*verify.Task
	// Fixtures is keyed by fixture name; a task's fixture field selects which pool to acquire from.
	Fixtures    map[string]*Fixture
	DB          *sql.DB
	Redis       *redis.Options
	Observer    observe.Observer
	StepTimeout time.Duration
	Metrics     *Metrics
}

// session holds the page connection and verification dependencies owned by envd for a single lease.
type session struct {
	mu     sync.Mutex
	pool   *pool.Pool
	lease  *pool.Lease
	env    *instance.Env
	task   *verify.Task
	tab    context.Context
	page   *action.Page
	redis  *redis.Client
	cancel func()
}

// Server implements envv1.EnvServiceServer.
type Server struct {
	envv1.UnimplementedEnvServiceServer
	deps Deps

	mu       sync.Mutex
	sessions map[string]*session
}

// NewServer constructs a Server.
func NewServer(deps Deps) *Server {
	if deps.StepTimeout == 0 {
		deps.StepTimeout = 30 * time.Second
	}
	if deps.Observer.ScreenshotWidth == 0 {
		deps.Observer = observe.Default()
	}
	return &Server{deps: deps, sessions: map[string]*session{}}
}

// Reset leases an instance from the task's pool, resets the app with the given seed, and opens the start page.
func (s *Server) Reset(ctx context.Context, req *envv1.ResetRequest) (*envv1.ResetResponse, error) {
	task, ok := s.deps.Tasks[req.GetTaskId()]
	if !ok {
		return nil, status.Errorf(codes.NotFound, "task %q not found", req.GetTaskId())
	}
	fx, ok := s.deps.Fixtures[task.Fixture]
	if !ok {
		return nil, status.Errorf(codes.FailedPrecondition, "no pool for fixture %q", task.Fixture)
	}
	var lease *pool.Lease
	var sess *session
	// An idle instance may already be broken (e.g., app container exited): quarantine it and retry with another.
	for attempt := 1; ; attempt++ {
		start := time.Now()
		l, err := fx.Pool.Acquire(ctx)
		if err != nil {
			return nil, status.Errorf(codes.Unavailable, "acquire: %v", err)
		}
		s.deps.Metrics.observeAcquire(task.Fixture, time.Since(start))
		sess, err = s.openSession(ctx, fx, l, task, req.GetSeed())
		if err == nil {
			lease = l
			break
		}
		_ = fx.Pool.MarkBroken(l.ID)
		_ = fx.Pool.Release(l.ID)
		if attempt == maxResetAttempts || ctx.Err() != nil {
			return nil, status.Errorf(codes.Internal, "prepare env: %v", err)
		}
		slog.Warn("env broken on reset, retrying", "lease", l.ID, "err", err)
	}
	expires, err := fx.Pool.Heartbeat(lease.ID)
	if err != nil {
		return nil, status.Errorf(codes.Internal, "heartbeat: %v", err)
	}
	s.mu.Lock()
	s.sessions[lease.ID] = sess
	s.mu.Unlock()
	// Close the page connection when the lease ends (released or expired).
	context.AfterFunc(lease.Ctx, func() {
		s.mu.Lock()
		delete(s.sessions, lease.ID)
		s.mu.Unlock()
		sess.cancel()
	})
	return &envv1.ResetResponse{
		EnvId:          lease.ID,
		CdpUrl:         sess.env.Browser.CDPURL,
		LeaseExpiresAt: timestamppb.New(expires),
	}, nil
}

func (s *Server) openSession(ctx context.Context, fx *Fixture, lease *pool.Lease, task *verify.Task, seed int64) (*session, error) {
	env, ok := lease.Slot.Data.(*instance.Env)
	if !ok || env.Browser == nil {
		return nil, errors.New("slot has no ready env")
	}
	ctx, cancel := mergeContext(lease.Ctx, ctx, s.deps.StepTimeout)
	defer cancel()
	if err := fx.Resetter.ResetApp(ctx, env.Inst, seed, fx.Now); err != nil {
		return nil, err
	}
	// Tie the page connection lifetime to the lease rather than this RPC.
	tab, cancelTab, err := sandbox.AttachPage(lease.Ctx, env.Browser.CDPURL)
	if err != nil {
		return nil, err
	}
	page, err := action.NewPage(tab)
	if err != nil {
		cancelTab()
		return nil, err
	}
	startURL := task.StartURL
	if startURL == "" {
		startURL = "/"
	}
	if !strings.HasPrefix(startURL, "http") {
		startURL = env.App.URL + startURL
	}
	if err := page.Do(ctx, &envv1.Action{Kind: &envv1.Action_Goto{Goto: &envv1.Goto{Url: startURL}}}); err != nil {
		cancelTab()
		return nil, err
	}
	opts := *s.deps.Redis
	opts.DB = env.Inst.RedisDB
	rdb := redis.NewClient(&opts)
	return &session{
		pool: fx.Pool, lease: lease, env: env, task: task, tab: tab, page: page, redis: rdb,
		cancel: func() {
			cancelTab()
			_ = rdb.Close()
		},
	}, nil
}

// Observe captures an observation along with milestone evaluation results.
func (s *Server) Observe(ctx context.Context, req *envv1.ObserveRequest) (*envv1.Observation, error) {
	sess, err := s.session(req.GetEnvId())
	if err != nil {
		return nil, err
	}
	sess.mu.Lock()
	defer sess.mu.Unlock()
	ctx, cancel := mergeContext(sess.lease.Ctx, ctx, s.deps.StepTimeout)
	defer cancel()
	r, err := s.deps.Observer.Observe(ctx, sess.tab)
	if err != nil {
		s.checkBroken(sess)
		return nil, status.Errorf(codes.Internal, "observe: %v", err)
	}
	return &envv1.Observation{
		Url:              r.URL,
		Title:            r.Title,
		Screenshot:       r.Screenshot,
		ScreenshotWidth:  int32(r.ScreenshotWidth),
		ScreenshotHeight: int32(r.ScreenshotHeight),
		ScreenshotScale:  r.ScreenshotScale,
		AxTree:           r.AXTree,
		Features: &envv1.PageFeatures{
			HasIframe:        r.Features.HasIframe,
			HasCanvas:        r.Features.HasCanvas,
			ShadowRootCount:  int32(r.Features.ShadowRootCount),
			InteractiveCount: int32(r.Features.InteractiveCount),
		},
		Milestones: verify.Milestones(ctx, sess.task, s.verifyEnv(sess, "")),
	}, nil
}

// Step executes a single atomic action.
func (s *Server) Step(ctx context.Context, req *envv1.StepRequest) (*envv1.StepResponse, error) {
	sess, err := s.session(req.GetEnvId())
	if err != nil {
		return nil, err
	}
	sess.mu.Lock()
	defer sess.mu.Unlock()
	ctx, cancel := mergeContext(sess.lease.Ctx, ctx, s.deps.StepTimeout)
	defer cancel()
	if err := sess.page.Do(ctx, req.GetAction()); err != nil {
		if errors.Is(err, action.ErrInvalidAction) {
			return nil, status.Error(codes.InvalidArgument, err.Error())
		}
		s.checkBroken(sess)
		return nil, status.Errorf(codes.Internal, "step: %v", err)
	}
	return &envv1.StepResponse{}, nil
}

// Verify evaluates ground-truth state against the task definition.
func (s *Server) Verify(ctx context.Context, req *envv1.VerifyRequest) (*envv1.VerifyResponse, error) {
	sess, err := s.session(req.GetEnvId())
	if err != nil {
		return nil, err
	}
	sess.mu.Lock()
	defer sess.mu.Unlock()
	ctx, cancel := mergeContext(sess.lease.Ctx, ctx, s.deps.StepTimeout)
	defer cancel()
	ok, checks := verify.Verify(ctx, sess.task, s.verifyEnv(sess, req.GetAnswer()))
	return &envv1.VerifyResponse{Success: ok, Checks: checks}, nil
}

// Heartbeat extends the lease.
func (s *Server) Heartbeat(_ context.Context, req *envv1.HeartbeatRequest) (*envv1.HeartbeatResponse, error) {
	sess, err := s.session(req.GetEnvId())
	if err != nil {
		return nil, err
	}
	expires, err := sess.pool.Heartbeat(req.GetEnvId())
	if err != nil {
		return nil, status.Error(codes.NotFound, err.Error())
	}
	return &envv1.HeartbeatResponse{LeaseExpiresAt: timestamppb.New(expires)}, nil
}

// Release returns the instance to its pool.
func (s *Server) Release(_ context.Context, req *envv1.ReleaseRequest) (*envv1.ReleaseResponse, error) {
	sess, err := s.session(req.GetEnvId())
	if err != nil {
		return nil, err
	}
	if err := sess.pool.Release(req.GetEnvId()); err != nil {
		return nil, status.Error(codes.NotFound, err.Error())
	}
	return &envv1.ReleaseResponse{}, nil
}

func (s *Server) session(envID string) (*session, error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	sess, ok := s.sessions[envID]
	if !ok || sess.lease.Ctx.Err() != nil {
		return nil, status.Errorf(codes.NotFound, "env %q not found or lease ended", envID)
	}
	return sess, nil
}

// checkBroken marks the instance broken if its browser process has already exited so it will be quarantined on release.
func (s *Server) checkBroken(sess *session) {
	select {
	case <-sess.env.Browser.Done():
		_ = sess.pool.MarkBroken(sess.lease.ID)
		slog.Warn("browser exited, env marked broken", "lease", sess.lease.ID)
	default:
	}
}

func (s *Server) verifyEnv(sess *session, answer string) verify.Env {
	return verify.Env{
		SQL:    verify.MySQL{DB: s.deps.DB, Schema: sess.env.Inst.Schema},
		KV:     verify.Redis{Client: sess.redis},
		Page:   verify.Chrome{Tab: sess.tab},
		Answer: answer,
	}
}

// mergeContext combines three levels of context: the lease context as parent, RPC cancellation propagated down, plus a per-call timeout.
func mergeContext(lease, rpc context.Context, timeout time.Duration) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithTimeout(lease, timeout)
	stop := context.AfterFunc(rpc, cancel)
	return ctx, func() {
		stop()
		cancel()
	}
}
