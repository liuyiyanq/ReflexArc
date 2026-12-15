package pool

import (
	"context"
	"log/slog"
	"sync"

	"github.com/pkg/errors"
)

// Group coordinates reserved and shared capacity across multiple apps. Locks are only held for state transitions; backend I/O always runs outside the lock.
type Group struct {
	mu       sync.Mutex
	capacity int
	pools    map[*Pool]struct{}
	changed  chan struct{}
	evicting bool
}

// NewGroup creates a shared capacity group whose slot indices also serve as global Redis DB numbers.
func NewGroup(capacity int) *Group {
	return &Group{capacity: capacity, pools: make(map[*Pool]struct{}), changed: make(chan struct{})}
}

func (g *Group) register(p *Pool) error {
	g.mu.Lock()
	defer g.mu.Unlock()
	reserved := p.cfg.Reserved
	if reserved < p.cfg.MinIdle || reserved > p.cfg.MaxSize || p.cfg.MaxSize > g.capacity {
		return errors.Errorf("invalid capacity for pool %s", p.cfg.Name)
	}
	for other := range g.pools {
		reserved += max(len(other.slots), other.cfg.Reserved)
	}
	if reserved > g.capacity {
		return errors.Errorf("allocated or reserved slots %d exceed capacity %d", reserved, g.capacity)
	}
	g.pools[p] = struct{}{}
	return nil
}

// allocateLocked deducts unused reserved capacity of other pools first so hot apps cannot starve others.
func (g *Group) allocateLocked(p *Pool) int {
	available := g.capacity
	used := make(map[int]bool)
	for q := range g.pools {
		n := len(q.slots)
		if q != p && !q.closed {
			n = max(n, q.cfg.Reserved)
		}
		available -= n
		for _, st := range q.slots {
			used[st.slot.Index] = true
		}
	}
	if available <= 0 {
		return 0
	}
	for i := 1; i <= g.capacity; i++ {
		if !used[i] {
			return i
		}
	}
	return 0
}

// evictLocked evicts at most one longest-idle shared instance at a time to prevent over-eviction when multiple waiters wake up.
func (g *Group) evictLocked(requester *Pool) {
	if g.evicting {
		return
	}
	var owner *Pool
	var oldest *slotState
	for q := range g.pools {
		if q == requester || q.closed || len(q.idle) <= max(q.waiting, q.cfg.MinIdle) {
			continue
		}
		if len(q.slots)-q.countLocked(StateQuarantined) <= q.cfg.Reserved {
			continue
		}
		st := q.slots[q.idle[0]]
		if oldest == nil || st.since.Before(oldest.since) {
			owner, oldest = q, st
		}
	}
	if owner == nil {
		return
	}
	owner.idle = owner.idle[1:]
	oldest.state = StateEvicting
	g.evicting = true
	owner.eg.Go(func() error {
		ctx, cancel := context.WithTimeout(context.WithoutCancel(owner.ctx), owner.cfg.OpTimeout)
		defer cancel()
		err := owner.backend.Destroy(ctx, oldest.slot)
		g.mu.Lock()
		defer g.mu.Unlock()
		g.evicting = false
		if err != nil {
			// Container may still be using the Redis DB; keep the slot reserved and retry cleanup when closing the pool.
			oldest.state = StateQuarantined
			owner.quarantined++
			slog.Error("evict slot", "pool", owner.cfg.Name, "slot", oldest.slot.ID, "err", err)
		} else {
			delete(owner.slots, oldest.slot.ID)
		}
		owner.notifyLocked()
		return nil
	})
}
