package pool

import (
	"context"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/pkg/errors"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

// fakeBackend counts operations and allows injecting per-slot failures.
type fakeBackend struct {
	mu          sync.Mutex
	created     int
	recycled    int
	destroyed   map[int]bool
	failCreate  func(id int) bool
	failRecycle func(id int) bool
	delay       time.Duration
}

func newFake() *fakeBackend { return &fakeBackend{destroyed: map[int]bool{}} }

func (f *fakeBackend) Create(ctx context.Context, s *Slot) error {
	if err := f.sleep(ctx); err != nil {
		return err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.created++
	if f.failCreate != nil && f.failCreate(s.ID) {
		return errors.New("create failed")
	}
	return nil
}

func (f *fakeBackend) Recycle(ctx context.Context, s *Slot) error {
	if err := f.sleep(ctx); err != nil {
		return err
	}
	f.mu.Lock()
	defer f.mu.Unlock()
	f.recycled++
	if f.failRecycle != nil && f.failRecycle(s.ID) {
		return errors.New("recycle failed")
	}
	return nil
}

func (f *fakeBackend) Destroy(_ context.Context, s *Slot) error {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.destroyed[s.ID] = true
	return nil
}

func (f *fakeBackend) sleep(ctx context.Context) error {
	if f.delay == 0 {
		return nil
	}
	select {
	case <-time.After(f.delay):
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (f *fakeBackend) isDestroyed(id int) bool {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.destroyed[id]
}

func newPool(t *testing.T, cfg Config, b Backend) *Pool {
	t.Helper()
	if cfg.Name == "" {
		cfg.Name = "shop"
	}
	p, err := New(context.Background(), cfg, b)
	require.NoError(t, err)
	t.Cleanup(func() { _ = p.Close(context.Background()) })
	return p
}

func eventually(t *testing.T, cond func() bool, msg string) {
	t.Helper()
	require.Eventually(t, cond, 3*time.Second, 10*time.Millisecond, msg)
}

func countState(p *Pool, s State) int { return p.Stats().ByState[s] }

func TestNew(t *testing.T) {
	tests := []struct {
		name    string
		cfg     Config
		backend Backend
		wantErr bool
	}{
		{name: "valid", cfg: Config{Name: "a", MinIdle: 1, MaxSize: 2}, backend: newFake()},
		{name: "nil backend", cfg: Config{Name: "a", MaxSize: 1}, wantErr: true},
		{name: "zero max_size", cfg: Config{Name: "a"}, backend: newFake(), wantErr: true},
		{name: "min_idle exceeds max_size", cfg: Config{Name: "a", MinIdle: 3, MaxSize: 2}, backend: newFake(), wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			p, err := New(context.Background(), tt.cfg, tt.backend)
			assert.Equal(t, tt.wantErr, err != nil)
			if p != nil {
				_ = p.Close(context.Background())
			}
		})
	}
}

// TestPool_StateMachine covers all state machine transitions.
func TestPool_StateMachine(t *testing.T) {
	ctx := context.Background()

	t.Run("warming->idle->leased->resetting->idle", func(t *testing.T) {
		b := newFake()
		b.delay = 100 * time.Millisecond
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		eventually(t, func() bool { return countState(p, StateWarming) == 1 }, "warming")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "warmed up to idle")
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		assert.Equal(t, 1, countState(p, StateLeased))
		require.NoError(t, p.Release(l.ID))
		assert.Error(t, l.Ctx.Err(), "lease context canceled after release")
		assert.Equal(t, 1, countState(p, StateResetting))
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "returned to idle after recycle")
		assert.Equal(t, int64(1), p.Stats().Recycled)
	})

	t.Run("repeated recycle failures -> quarantined -> destroy and replace", func(t *testing.T) {
		b := newFake()
		b.failRecycle = func(id int) bool { return id == 1 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, MaxFailures: 3}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.Equal(t, 1, l.Slot.ID)
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return b.isDestroyed(1) }, "slot 1 destroyed")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "replacement slot ready")
		assert.Equal(t, int64(1), p.Stats().Quarantined)
		l2, err := p.Acquire(ctx)
		require.NoError(t, err)
		assert.Equal(t, 2, l2.Slot.ID)
		assert.Equal(t, 1, l2.Slot.Index, "replacement reuses evicted slot index")
		b.mu.Lock()
		assert.Equal(t, 3, b.recycled)
		b.mu.Unlock()
	})

	t.Run("recycle retries succeed below failure limit", func(t *testing.T) {
		b := newFake()
		var n atomic.Int32
		b.failRecycle = func(int) bool { return n.Add(1) < 3 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, MaxFailures: 3}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "third recycle attempt succeeds")
		assert.Equal(t, int64(0), p.Stats().Quarantined)
	})

	t.Run("create failure -> quarantined -> recreate", func(t *testing.T) {
		b := newFake()
		b.failCreate = func(id int) bool { return id == 1 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		time.Sleep(500 * time.Millisecond)
		b.mu.Lock()
		assert.Equal(t, 1, b.created, "no new creation during backoff")
		b.mu.Unlock()
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "second slot ready")
		assert.True(t, b.isDestroyed(1))
		assert.Equal(t, int64(1), p.Stats().Quarantined)
	})

	t.Run("broken slot is quarantined directly on release", func(t *testing.T) {
		b := newFake()
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.NoError(t, p.MarkBroken(l.ID))
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return b.isDestroyed(l.Slot.ID) }, "broken slot destroyed")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "replaced")
		b.mu.Lock()
		assert.Equal(t, 0, b.recycled, "broken slot bypasses recycle")
		b.mu.Unlock()
	})
}

// TestPool_Lease covers heartbeat renewal, expiration reaping after worker crash, and MaxLease enforcement.
func TestPool_Lease(t *testing.T) {
	ctx := context.Background()

	t.Run("lease expires without heartbeat and returns instance to idle", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, LeaseTTL: 300 * time.Millisecond}, newFake())
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		eventually(t, func() bool { return l.Ctx.Err() != nil }, "lease context canceled")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "instance returned to idle")
		assert.Equal(t, int64(1), p.Stats().Expired)
		assert.ErrorIs(t, p.Release(l.ID), ErrLeaseNotFound)
		_, err = p.Heartbeat(l.ID)
		assert.ErrorIs(t, err, ErrLeaseNotFound)
	})

	t.Run("lease stays alive with continuous heartbeats", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, LeaseTTL: 300 * time.Millisecond}, newFake())
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		for i := 0; i < 8; i++ {
			time.Sleep(100 * time.Millisecond)
			exp, err := p.Heartbeat(l.ID)
			require.NoError(t, err)
			assert.True(t, exp.After(time.Now()))
		}
		assert.NoError(t, l.Ctx.Err())
		got, err := p.Get(l.ID)
		require.NoError(t, err)
		assert.Equal(t, l, got)
	})

	t.Run("lease reaped at MaxLease even with heartbeats", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, LeaseTTL: time.Second, MaxLease: 300 * time.Millisecond}, newFake())
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		eventually(t, func() bool {
			_, _ = p.Heartbeat(l.ID)
			return l.Ctx.Err() != nil
		}, "reached MaxLease")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "returned to idle")
	})

	t.Run("stale lease ID cannot affect new lease", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, newFake())
		l1, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.NoError(t, p.Release(l1.ID))
		l2, err := p.Acquire(ctx)
		require.NoError(t, err)
		assert.Equal(t, l1.Slot.ID, l2.Slot.ID)
		assert.NotEqual(t, l1.ID, l2.ID)
		assert.ErrorIs(t, p.Release(l1.ID), ErrLeaseNotFound)
		assert.ErrorIs(t, p.Release("other-1-1"), ErrLeaseNotFound)
		assert.NoError(t, p.Release(l2.ID))
	})
}

func TestPool_Acquire(t *testing.T) {
	t.Run("waits at capacity and returns context error on timeout", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 0, MaxSize: 1}, newFake())
		l, err := p.Acquire(context.Background())
		require.NoError(t, err)
		ctx, cancel := context.WithTimeout(context.Background(), 200*time.Millisecond)
		defer cancel()
		_, err = p.Acquire(ctx)
		assert.ErrorIs(t, err, context.DeadlineExceeded)

		done := make(chan *Lease)
		go func() {
			l2, err := p.Acquire(context.Background())
			assert.NoError(t, err)
			done <- l2
		}()
		time.Sleep(50 * time.Millisecond)
		require.NoError(t, p.Release(l.ID))
		select {
		case l2 := <-done:
			assert.Equal(t, l.Slot.ID, l2.Slot.ID)
		case <-time.After(3 * time.Second):
			t.Fatal("waiter did not receive instance after release")
		}
	})

	t.Run("warms instances in parallel for multiple waiters", func(t *testing.T) {
		b := newFake()
		b.delay = 300 * time.Millisecond
		p := newPool(t, Config{MinIdle: 0, MaxSize: 4}, b)
		start := time.Now()
		var wg sync.WaitGroup
		for i := 0; i < 4; i++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				_, err := p.Acquire(context.Background())
				assert.NoError(t, err)
			}()
		}
		wg.Wait()
		assert.Less(t, time.Since(start), 900*time.Millisecond, "4 instances should be created in parallel")
		assert.Equal(t, 4, countState(p, StateLeased))
	})

	t.Run("concurrent acquires never lease the same instance twice", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 2, MaxSize: 3}, newFake())
		var inUse sync.Map
		var wg sync.WaitGroup
		for w := 0; w < 12; w++ {
			wg.Add(1)
			go func() {
				defer wg.Done()
				for i := 0; i < 10; i++ {
					l, err := p.Acquire(context.Background())
					if !assert.NoError(t, err) {
						return
					}
					_, dup := inUse.LoadOrStore(l.Slot.ID, true)
					assert.False(t, dup, "instance %d leased twice concurrently", l.Slot.ID)
					time.Sleep(time.Millisecond)
					inUse.Delete(l.Slot.ID)
					assert.NoError(t, p.Release(l.ID))
				}
			}()
		}
		wg.Wait()
		total := 0
		for _, n := range p.Stats().ByState {
			total += n
		}
		assert.LessOrEqual(t, total, 3, "total instances must not exceed MaxSize")
	})
}

func Test_createBackoff(t *testing.T) {
	tests := []struct {
		name string
		n    int
		want time.Duration
	}{
		{name: "first failure", n: 1, want: time.Second},
		{name: "exponential doubling", n: 3, want: 4 * time.Second},
		{name: "capped at 30s", n: 6, want: 30 * time.Second},
		{name: "large n does not overflow", n: 100, want: 30 * time.Second},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			assert.Equal(t, tt.want, createBackoff(tt.n))
		})
	}
}

func TestPool_Close(t *testing.T) {
	b := newFake()
	p, err := New(context.Background(), Config{Name: "shop", MinIdle: 2, MaxSize: 3}, b)
	require.NoError(t, err)
	eventually(t, func() bool { return countState(p, StateIdle) == 2 }, "two warmed up")
	l, err := p.Acquire(context.Background())
	require.NoError(t, err)
	require.NoError(t, p.Close(context.Background()))
	assert.Error(t, l.Ctx.Err())
	for id := 1; id <= 2; id++ {
		assert.True(t, b.isDestroyed(id), "instance %d should be destroyed", id)
	}
	_, err = p.Acquire(context.Background())
	assert.ErrorIs(t, err, ErrClosed)
	assert.NoError(t, p.Close(context.Background()), "repeated close")
}
