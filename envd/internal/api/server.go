// Package api 实现 envd 的 gRPC handler：把环境池、观测、动作和判定组装成 EnvService.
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

// maxResetAttempts 是 Reset 遇到坏实例时最多尝试的实例数.
const maxResetAttempts = 3

// Fixture 是一个 fixture 对应的池及其参数.
type Fixture struct {
	Pool     *pool.Pool
	Resetter *reset.Resetter
	// Now 是 fixture 的冻结时间
	Now time.Time
}

// Deps 是 Server 的依赖.
type Deps struct {
	// Tasks 以任务 id 为键
	Tasks map[string]*verify.Task
	// Fixtures 以 fixture 名为键，任务的 fixture 字段决定从哪个池取实例
	Fixtures    map[string]*Fixture
	DB          *sql.DB
	Redis       *redis.Options
	Observer    observe.Observer
	StepTimeout time.Duration
	Metrics     *Metrics
}

// session 是一次租约期间 envd 持有的页面连接和判定依赖.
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

// Server 实现 envv1.EnvServiceServer.
type Server struct {
	envv1.UnimplementedEnvServiceServer
	deps Deps

	mu       sync.Mutex
	sessions map[string]*session
}

// NewServer 创建 Server.
func NewServer(deps Deps) *Server {
	if deps.StepTimeout == 0 {
		deps.StepTimeout = 30 * time.Second
	}
	if deps.Observer.ScreenshotWidth == 0 {
		deps.Observer = observe.Default()
	}
	return &Server{deps: deps, sessions: map[string]*session{}}
}

// Reset 从任务对应的池里租一个实例，按 seed 重置 App，打开起始页.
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
	// 空闲实例可能已经坏了（如 App 容器退出）：剔除后换一个实例重试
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
	// 租约结束（归还、过期）时断开页面连接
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
	// 页面连接跟随租约，而不是这次 RPC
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

// Observe 采集观测，并附上里程碑判定.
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

// Step 执行一个原子动作.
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

// Verify 按任务定义检查真实状态.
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

// Heartbeat 续租.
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

// Release 归还实例.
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

// checkBroken 在浏览器进程已经退出时标记实例损坏，归还后直接剔除.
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

// mergeContext 组合三级 context：租约级 context 是父级，RPC 的取消也会传下来，再加单次调用的超时.
func mergeContext(lease, rpc context.Context, timeout time.Duration) (context.Context, context.CancelFunc) {
	ctx, cancel := context.WithTimeout(lease, timeout)
	stop := context.AfterFunc(rpc, cancel)
	return ctx, func() {
		stop()
		cancel()
	}
}
