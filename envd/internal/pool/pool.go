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

// State represents the lifecycle state of an instance.
type State string

// Instance state machine: warming -> idle -> leased -> resetting -> idle; repeated create or recycle failures move an instance to quarantined before destruction.
const (
	StateWarming     State = "warming"
	StateIdle        State = "idle"
	StateEvicting    State = "evicting"
	StateLeased      State = "leased"
	StateResetting   State = "resetting"
	StateQuarantined State = "quarantined"
)

// Pool errors.
var (
	ErrClosed        = errors.New("pool closed")
	ErrLeaseNotFound = errors.New("lease not found or expired")
)

// Slot represents a single instance in the pool; Data is defined and owned by Backend.
type Slot struct {
	// ID increases monotonically within a pool and is used for lease and container naming.
	ID int
	// Index is a unique slot number within the group, reusable only after the instance is destroyed.
	Index int
	Data  any
}

// Backend manages the underlying resources of an instance (app container, database, browser); Pool handles state and leases.
type Backend interface {
	// Create provisions a new instance and readies it for leasing.
	Create(ctx context.Context, s *Slot) error
	// Recycle resets an instance after release (relaunching the browser and cloning data) before returning it to idle.
	Recycle(ctx context.Context, s *Slot) error
	// Destroy releases all resources owned by the instance.
	Destroy(ctx context.Context, s *Slot) error
}

// Config configures a Pool.
type Config struct {
	// When Group is non-nil, Reserved is this app's guaranteed capacity and MaxSize includes borrowable shared slots.
	Group    *Group
	Reserved int
	Name     string
	MinIdle  int
	MaxSize  int
	// LeaseTTL is the heartbeat timeout: if no heartbeat arrives within this duration, the lease expires and the instance is reclaimed.
	LeaseTTL time.Duration
	// MaxLease is the maximum total duration of a single trajectory.
	MaxLease time.Duration
	// MaxFailures is the consecutive failure threshold before an instance is quarantined.
	MaxFailures int
	// OpTimeout is the timeout for a single Create, Recycle, or Destroy call.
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

// Lease represents an active lease; Ctx is canceled on release, heartbeat timeout, or when MaxLease is reached.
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

// Stats is a snapshot of pool state for metrics export.
type Stats struct {
	ByState     map[State]int
	Quarantined int64
	Recycled    int64
	Expired     int64
}

// Pool manages creation, leasing, recycling, and quarantine for one class of instances.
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

	// createFailures counts consecutive creation failures to determine backoff before the next attempt.
	createFailures int
}

// New creates a Pool and starts background replenishment and lease-reaping goroutines.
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

// Acquire leases an idle instance, triggering creation when none are idle and capacity allows, then waiting.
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

// Heartbeat extends the lease and returns the new expiration time.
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

// Get returns a still-active lease.
func (p *Pool) Get(leaseID string) (*Lease, error) {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	st, err := p.findLeaseLocked(leaseID)
	if err != nil {
		return nil, err
	}
	return st.lease, nil
}

// MarkBroken marks the instance as broken (e.g., CDP disconnected) so it is quarantined instead of recycled on release.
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

// Release returns an instance: cancels its lease context and asynchronously recycles it back to idle.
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

// Stats returns per-state instance counts and cumulative counters.
func (p *Pool) Stats() Stats {
	p.group.mu.Lock()
	defer p.group.mu.Unlock()
	s := Stats{ByState: map[State]int{}, Quarantined: p.quarantined, Recycled: p.recycled, Expired: p.expired}
	for _, st := range p.slots {
		s.ByState[st.state]++
	}
	return s
}

// Close stops accepting new leases, waits for background goroutines to exit, and destroys all instances.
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

// endLeaseLocked terminates a lease: cancels the lease context, transitions to resetting, and starts async recycling.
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

// quarantine evicts an instance: destroys its resources and removes it from the pool so replenishLoop can replace it.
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
			// Keep the failed slot occupied during backoff so replenishLoop does not spin and flood logs on backend or config errors.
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

// createBackoff returns the wait duration after the n-th consecutive creation failure: doubles from 1s up to 30s.
func createBackoff(n int) time.Duration {
	const maxBackoff = 30 * time.Second
	if n > 6 {
		return maxBackoff
	}
	return min(time.Second<<(n-1), maxBackoff)
}

// replenishLoop pre-warms within reserved capacity so background warming does not compete with other apps for shared slots.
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

// reapLoop reclaims leases that missed heartbeats or exceeded MaxLease so instances never leak if a worker crashes.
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

// notifyLocked wakes all goroutines waiting on state changes.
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
