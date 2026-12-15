package pool

import (
	"context"
	"log/slog"
	"sync"

	"github.com/pkg/errors"
)

// Group 管理多个应用的保底和共享容量。组内只在变更实例状态时持锁，后端 I/O 始终在锁外执行。
type Group struct {
	mu       sync.Mutex
	capacity int
	pools    map[*Pool]struct{}
	changed  chan struct{}
	evicting bool
}

// NewGroup 创建共享容量组，槽位编号也是全局 Redis db 编号。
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

// allocateLocked 先扣除其他池尚未使用的保底，避免热点应用占满全局容量。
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

// evictLocked 每次只淘汰一个最久空闲的共享实例，防止等待者被重复唤醒时过量淘汰。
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
			// 容器可能仍在使用 Redis db，保留槽位，关闭池时重试清理。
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
