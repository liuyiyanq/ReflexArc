package pool

import (
	"context"
	"fmt"
	"log/slog"
	"strconv"
	"strings"
	"time"

	"github.com/pkg/errors"
	"golang.org/x/sync/errgroup"
)

// State 是实例的状态.
type State string

// 实例状态机：warming → idle → leased → resetting → idle；创建或回收失败过多进入 quarantined 后被销毁.
const (
	StateWarming     State = "warming"
	StateIdle        State = "idle"
	StateEvicting    State = "evicting"
	StateLeased      State = "leased"
	StateResetting   State = "resetting"
	StateQuarantined State = "quarantined"
)

// 池的错误.
var (
	ErrClosed        = errors.New("pool closed")
	ErrLeaseNotFound = errors.New("lease not found or expired")
)

// Slot 是池里的一个实例；Data 由 Backend 自己定义和使用.
type Slot struct {
	// ID 在池内单调递增，用于租约和容器命名
	ID int
	// Index 是组内唯一的槽位号，实例销毁后才能分配给其他实例。
	Index int
	Data  any
}

// Backend 负责实例背后的真实资源（App 容器、数据库、浏览器）；池只管状态和租约.
type Backend interface {
	// Create 新建实例并准备到可租用状态
	Create(ctx context.Context, s *Slot) error
	// Recycle 在归还后重置实例（重建浏览器、克隆数据），完成后实例回到空闲
	Recycle(ctx context.Context, s *Slot) error
	// Destroy 释放实例的全部资源
	Destroy(ctx context.Context, s *Slot) error
}

// Config 是一个池的参数.
type Config struct {
	// Group 非空时，Reserved 为本应用保底容量，MaxSize 包含可借用的共享名额。
	Group    *Group
	Reserved int
	Name     string
	MinIdle  int
	MaxSize  int
	// LeaseTTL 是心跳超时：超过这么久没有心跳，租约过期并回收实例
	LeaseTTL time.Duration
	// MaxLease 是一条轨迹的总时长上限
	MaxLease time.Duration
	// MaxFailures 是同一实例连续失败多少次后剔除
	MaxFailures int
	// OpTimeout 是单次 Create / Recycle / Destroy 的超时
	OpTimeout time.Duration
}

func (c *Config) withDefaults() {
	if c.LeaseTTL == 0 {
		c.LeaseTTL = 30 * time.Second
	}
	if c.MaxLease == 0 {
		c.MaxLease = 10 * time.Minute
	}
	if c.MaxFailures == 0 {
		c.MaxFailures = 3
	}
	if c.OpTimeout == 0 {
		c.OpTimeout = 60 * time.Second
	}
}

// Lease 是一次租用；Ctx 在归还、心跳超时或超过 MaxLease 时取消.
type Lease struct {
	ID   string
	Slot *Slot
	Ctx  context.Context
}

type slotState struct {
	slot     *Slot
	state    State
	failures int
	broken   bool
	leaseID  string
	expires  time.Time
	cancel   context.CancelFunc
	lease    *Lease
	since    time.Time
}

// Stats 是池的快照，供指标导出.
type Stats struct {
	ByState     map[State]int
	Quarantined int64
	Recycled    int64
	Expired     int64
}

// Pool 管理同一类实例的创建、租用、回收和剔除.
type Pool struct {
	cfg     Config
	backend Backend

	ctx    context.Context
	cancel context.CancelFunc
	eg     *errgroup.Group

	group       *Group
	slots       map[int]*slotState
	idle        []int
	nextID      int
	leaseSeq    int64
	waiting     int
	closed      bool
	quarantined int64
	recycled    int64
	expired     int64

	// createFailures 是连续创建失败的次数，决定下次补位前的退避时长
	createFailures int
}

// New 创建池并启动补位和过期回收协程.
func New(parent context.Context, cfg Config, backend Backend) (*Pool, error) {
	if backend == nil {
		return nil, errors.New("backend is nil")
	}
	cfg.withDefaults()
	if cfg.MaxSize <= 0 || cfg.MinIdle < 0 || cfg.MinIdle > cfg.MaxSize {
		return nil, errors.Errorf("invalid pool size: min_idle=%d max_size=%d", cfg.MinIdle, cfg.MaxSize)
	}
	group := cfg.Group
	if group == nil {
		group = NewGroup(cfg.MaxSize)
		cfg.Reserved = cfg.MaxSize
	}
	ctx, cancel := context.WithCancel(parent)
	eg, ctx := errgroup.WithContext(ctx)
	p := &Pool{
		cfg: cfg, backend: backend, ctx: ctx, cancel: cancel, eg: eg,
		slots: map[int]*slotState{}, group: group,
	}
	if err := group.register(p); err != nil {
		cancel()
		return nil, err
	}
	eg.Go(p.replenishLoop)
	eg.Go(p.reapLoop)
	return p, nil
}

// Acquire 租用一个空闲实例；没有空闲且未达上限时触发新建，然后等待.
func (p *Pool) Acquire(ctx context.Context) (*Lease, error) {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	p.waiting++
	defer func() {
		p.waiting--
		if ctx.Err() != nil && len(p.idle) > 0 {
			p.notifyLocked()
		}
	}()
	for {
		if p.closed || p.ctx.Err() != nil {
			return nil, ErrClosed
		}
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		if len(p.idle) > 0 {
			var id int
			if p.cfg.Group == nil {
				id, p.idle = p.idle[0], p.idle[1:]
			} else {
				last := len(p.idle) - 1
				id, p.idle = p.idle[last], p.idle[:last]
			}
			return p.leaseLocked(p.slots[id]), nil
		}
		if len(p.slots) < p.cfg.MaxSize && p.countLocked(StateWarming) < p.waiting {
			if !p.createLocked() {
				p.group.evictLocked(p)
			}
		}
		wait := p.group.changed
		p.group.mu.Unlock()
		select {
		case <-wait:
		case <-ctx.Done():
		case <-p.ctx.Done():
		}
		p.group.mu.Lock()
	}
}

// Heartbeat 续租，返回新的过期时间.
func (p *Pool) Heartbeat(leaseID string) (time.Time, error) {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	st, err := p.findLeaseLocked(leaseID)
	if err != nil {
		return time.Time{}, err
	}
	st.expires = time.Now().Add(p.cfg.LeaseTTL)
	return st.expires, nil
}

// Get 返回仍然有效的租约.
func (p *Pool) Get(leaseID string) (*Lease, error) {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	st, err := p.findLeaseLocked(leaseID)
	if err != nil {
		return nil, err
	}
	return st.lease, nil
}

// MarkBroken 标记实例已损坏（如 CDP 断开），归还后直接剔除而不是回收.
func (p *Pool) MarkBroken(leaseID string) error {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	st, err := p.findLeaseLocked(leaseID)
	if err != nil {
		return err
	}
	st.broken = true
	return nil
}

// Release 归还实例：取消租约 context，异步回收后回到空闲.
func (p *Pool) Release(leaseID string) error {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	st, err := p.findLeaseLocked(leaseID)
	if err != nil {
		return err
	}
	p.endLeaseLocked(st)
	return nil
}

// Stats 返回各状态的实例数和累计计数.
func (p *Pool) Stats() Stats {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	s := Stats{ByState: map[State]int{}, Quarantined: p.quarantined, Recycled: p.recycled, Expired: p.expired}
	for _, st := range p.slots {
		s.ByState[st.state]++
	}
	return s
}

// Close 停止接收新租用，等后台协程结束后销毁全部实例.
func (p *Pool) Close(ctx context.Context) error {
	p.group.mu.Lock()
	if p.closed {
		p.group.mu.Unlock()
		return nil
	}
	p.closed = true
	for _, st := range p.slots {
		if st.cancel != nil {
			st.cancel()
		}
	}
	p.group.mu.Unlock()
	p.cancel()
	_ = p.eg.Wait()

	p.group.mu.Lock()
	slots := make([]*slotState, 0, len(p.slots))
	for _, st := range p.slots {
		slots = append(slots, st)
	}
	p.idle = nil
	p.group.mu.Unlock()

	var firstErr error
	for _, st := range slots {
		if err := p.backend.Destroy(ctx, st.slot); err != nil {
			if firstErr == nil {
				firstErr = errors.Wrapf(err, "destroy slot %d", st.slot.ID)
			}
			continue
		}
		p.group.mu.Lock()
		delete(p.slots, st.slot.ID)
		p.group.mu.Unlock()
	}
	p.group.mu.Lock()
	if len(p.slots) == 0 {
		delete(p.group.pools, p)
	}
	p.notifyLocked()
	p.group.mu.Unlock()
	return firstErr
}

func (p *Pool) leaseLocked(st *slotState) *Lease {
	p.leaseSeq++
	st.state = StateLeased
	st.since = time.Now()
	st.leaseID = fmt.Sprintf("%s-%d-%d", p.cfg.Name, st.slot.ID, p.leaseSeq)
	st.expires = time.Now().Add(p.cfg.LeaseTTL)
	ctx, cancel := context.WithTimeout(p.ctx, p.cfg.MaxLease)
	st.cancel = cancel
	st.lease = &Lease{ID: st.leaseID, Slot: st.slot, Ctx: ctx}
	p.notifyLocked()
	return st.lease
}

func (p *Pool) findLeaseLocked(leaseID string) (*slotState, error) {
	id, ok := slotIDFromLease(p.cfg.Name, leaseID)
	if !ok {
		return nil, ErrLeaseNotFound
	}
	st := p.slots[id]
	if st == nil || st.state != StateLeased || st.leaseID != leaseID {
		return nil, ErrLeaseNotFound
	}
	return st, nil
}

// endLeaseLocked 结束租约：先取消租约 context，再进入 resetting 并异步回收.
func (p *Pool) endLeaseLocked(st *slotState) {
	st.cancel()
	st.cancel, st.lease, st.leaseID = nil, nil, ""
	st.state = StateResetting
	st.since = time.Now()
	broken := st.broken
	st.broken = false
	p.notifyLocked()
	if p.closed {
		return
	}
	p.eg.Go(func() error {
		if broken {
			p.quarantine(st, errors.New("marked broken"))
			return nil
		}
		p.recycle(st)
		return nil
	})
}

func (p *Pool) recycle(st *slotState) {
	for {
		ctx, cancel := context.WithTimeout(p.ctx, p.cfg.OpTimeout)
		err := p.backend.Recycle(ctx, st.slot)
		cancel()
		p.group.mu.Lock()
		if err == nil {
			st.failures = 0
			st.state = StateIdle
			st.since = time.Now()
			p.recycled++
			if !p.closed {
				p.idle = append(p.idle, st.slot.ID)
			}
			p.notifyLocked()
			p.group.mu.Unlock()
			return
		}
		st.failures++
		failures := st.failures
		closed := p.closed || p.ctx.Err() != nil
		p.group.mu.Unlock()
		if closed {
			return
		}
		slog.Warn("recycle failed", "pool", p.cfg.Name, "slot", st.slot.ID, "failures", failures, "err", err)
		if failures >= p.cfg.MaxFailures {
			p.quarantine(st, err)
			return
		}
	}
}

// quarantine 剔除实例：销毁资源后从池中移除，由补位协程新建实例补上.
func (p *Pool) quarantine(st *slotState, cause error) {
	p.group.mu.Lock()
	st.state = StateQuarantined
	st.since = time.Now()
	p.quarantined++
	p.notifyLocked()
	p.group.mu.Unlock()
	slog.Warn("slot quarantined", "pool", p.cfg.Name, "slot", st.slot.ID, "cause", cause)

	ctx, cancel := context.WithTimeout(context.WithoutCancel(p.ctx), p.cfg.OpTimeout)
	defer cancel()
	if err := p.backend.Destroy(ctx, st.slot); err != nil {
		slog.Error("destroy quarantined slot", "pool", p.cfg.Name, "slot", st.slot.ID, "err", err)
		if p.cfg.Group != nil {
			return
		}
	}
	p.group.mu.Lock()
	delete(p.slots, st.slot.ID)
	p.notifyLocked()
	p.group.mu.Unlock()
}

func (p *Pool) createLocked() bool {
	index := p.group.allocateLocked(p)
	if index == 0 {
		return false
	}
	p.nextID++
	st := &slotState{slot: &Slot{ID: p.nextID, Index: index}, state: StateWarming, since: time.Now()}
	p.slots[st.slot.ID] = st
	p.notifyLocked()
	p.eg.Go(func() error {
		ctx, cancel := context.WithTimeout(p.ctx, p.cfg.OpTimeout)
		err := p.backend.Create(ctx, st.slot)
		cancel()
		if err != nil {
			p.group.mu.Lock()
			p.createFailures++
			wait := createBackoff(p.createFailures)
			p.group.mu.Unlock()
			slog.Warn("create slot failed", "pool", p.cfg.Name, "slot", st.slot.ID, "retry_in", wait, "err", err)
			// 退避期间失败的实例仍占着名额，补位协程不会立刻新建，后端故障或配置错误时不会空转刷日志
			select {
			case <-time.After(wait):
			case <-p.ctx.Done():
			}
			p.quarantine(st, err)
			return nil
		}
		p.group.mu.Lock()
		p.createFailures = 0
		st.state = StateIdle
		st.since = time.Now()
		if !p.closed {
			p.idle = append(p.idle, st.slot.ID)
		}
		p.notifyLocked()
		p.group.mu.Unlock()
		return nil
	})
	return true
}

// createBackoff 是第 n 次连续创建失败后的等待时长：从 1s 起翻倍，最多 30s.
func createBackoff(n int) time.Duration {
	const maxBackoff = 30 * time.Second
	if n > 6 {
		return maxBackoff
	}
	return min(time.Second<<(n-1), maxBackoff)
}

// replenishLoop 在保底范围内预热，避免后台补位与其他应用争抢共享名额。
func (p *Pool) replenishLoop() error {
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	for {
		p.group.mu.Lock()
		if !p.closed && p.ctx.Err() == nil {
			for len(p.idle)+p.countLocked(StateWarming) < p.cfg.MinIdle && len(p.slots) < p.cfg.Reserved {
				if !p.createLocked() {
					break
				}
			}
		}
		wait := p.group.changed
		p.group.mu.Unlock()
		select {
		case <-p.ctx.Done():
			return nil
		case <-wait:
		case <-tick.C:
		}
	}
}

// reapLoop 回收心跳超时或超过 MaxLease 的租约，Worker 崩溃时实例不会泄漏.
func (p *Pool) reapLoop() error {
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	for {
		select {
		case <-p.ctx.Done():
			return nil
		case <-tick.C:
		}
		now := time.Now()
		p.group.mu.Lock()
		for _, st := range p.slots {
			if st.state != StateLeased {
				continue
			}
			if now.After(st.expires) || st.lease.Ctx.Err() != nil {
				slog.Info("lease expired", "pool", p.cfg.Name, "lease", st.leaseID)
				p.expired++
				p.endLeaseLocked(st)
			}
		}
		p.group.mu.Unlock()
	}
}

func (p *Pool) countLocked(s State) int {
	n := 0
	for _, st := range p.slots {
		if st.state == s {
			n++
		}
	}
	return n
}

// notifyLocked 唤醒所有等待状态变化的协程.
func (p *Pool) notifyLocked() {
	close(p.group.changed)
	p.group.changed = make(chan struct{})
}

func slotIDFromLease(pool, leaseID string) (int, bool) {
	rest, ok := strings.CutPrefix(leaseID, pool+"-")
	if !ok {
		return 0, false
	}
	idStr, _, ok := strings.Cut(rest, "-")
	if !ok {
		return 0, false
	}
	id, err := strconv.Atoi(idStr)
	return id, err == nil
}
