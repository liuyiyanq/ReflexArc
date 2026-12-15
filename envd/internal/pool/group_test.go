package pool

import (
	"context"
	"sync"
	"testing"
	"time"

	"github.com/pkg/errors"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

type blockedDestroy struct {
	*fakeBackend
	started chan struct{}
	release chan struct{}
}

func (b *blockedDestroy) Destroy(ctx context.Context, s *Slot) error {
	select {
	case <-b.started:
		return b.fakeBackend.Destroy(ctx, s)
	default:
		close(b.started)
	}
	select {
	case <-b.release:
		return errors.New("destroy failed")
	case <-ctx.Done():
		return ctx.Err()
	}
}

func TestGroup_Acquire(t *testing.T) {
	tests := []struct {
		name string
		run  func(t *testing.T, ctx context.Context)
	}{
		{"unstarted pool still keeps reserved capacity", func(t *testing.T, ctx context.Context) {
			g := NewGroup(3)
			a := newPool(t, Config{Name: "a", MaxSize: 3, Reserved: 1, Group: g}, newFake())
			b := newPool(t, Config{Name: "b", MaxSize: 3, Reserved: 1, Group: g}, newFake())
			for range 2 {
				_, err := a.Acquire(ctx)
				require.NoError(t, err)
			}
			short, cancel := context.WithTimeout(ctx, 50*time.Millisecond)
			t.Cleanup(cancel)
			_, err := a.Acquire(short)
			assert.ErrorIs(t, err, context.DeadlineExceeded)
			l, err := b.Acquire(ctx)
			require.NoError(t, err)
			assert.Equal(t, 3, l.Slot.Index)
		}},
		{"LIFO within same app, evict oldest idle across apps", func(t *testing.T, ctx context.Context) {
			g := NewGroup(5)
			backend := newFake()
			a := newPool(t, Config{Name: "a", MaxSize: 3, Reserved: 1, Group: g}, backend)
			b := newPool(t, Config{Name: "b", MaxSize: 3, Reserved: 1, Group: g}, newFake())
			c := newPool(t, Config{Name: "c", MaxSize: 3, Reserved: 1, Group: g}, newFake())
			lease := func(p *Pool) *Lease {
				l, err := p.Acquire(ctx)
				require.NoError(t, err)
				return l
			}
			first, last, other := lease(a), lease(a), lease(b)
			lease(b)
			lease(c)
			require.NoError(t, a.Release(first.ID))
			eventually(t, func() bool { return countState(a, StateIdle) == 1 }, "first released")
			require.NoError(t, b.Release(other.ID))
			eventually(t, func() bool { return countState(b, StateIdle) == 1 }, "other pool also evictable")
			require.NoError(t, a.Release(last.ID))
			eventually(t, func() bool { return countState(a, StateIdle) == 2 }, "last released")
			assert.Equal(t, last.Slot.ID, lease(a).Slot.ID)
			assert.Equal(t, first.Slot.Index, lease(c).Slot.Index)
			assert.True(t, backend.isDestroyed(first.Slot.ID))
			assert.Equal(t, 1, countState(b, StateIdle))
			assert.Zero(t, a.Stats().Quarantined)
		}},
		{"slot not reused while destroying or after destroy failure", func(t *testing.T, ctx context.Context) {
			g := NewGroup(1)
			backend := &blockedDestroy{newFake(), make(chan struct{}), make(chan struct{})}
			a := newPool(t, Config{Name: "a", MaxSize: 1, Group: g, OpTimeout: time.Second}, backend)
			b := newPool(t, Config{Name: "b", MaxSize: 1, Group: g}, newFake())
			l, err := a.Acquire(ctx)
			require.NoError(t, err)
			require.NoError(t, a.Release(l.ID))
			short, cancel := context.WithCancel(ctx)
			t.Cleanup(cancel)
			result := make(chan error, 1)
			go func() { _, err := b.Acquire(short); result <- err }()
			select {
			case <-backend.started:
			case <-ctx.Done():
				t.Fatal("eviction not triggered")
			}
			assert.Equal(t, 1, countState(a, StateEvicting))
			assert.Empty(t, b.Stats().ByState)
			close(backend.release)
			eventually(t, func() bool { return countState(a, StateQuarantined) == 1 }, "quarantined on failure")
			cancel()
			assert.ErrorIs(t, <-result, context.Canceled)
			assert.Empty(t, b.Stats().ByState)
			require.NoError(t, a.Close(ctx))
			_, err = b.Acquire(ctx)
			assert.NoError(t, err)
		}},
		{"concurrent cross-pool acquires never double-allocate slots", func(t *testing.T, ctx context.Context) {
			g := NewGroup(4)
			pools := []*Pool{}
			for _, name := range []string{"a", "b", "c"} {
				pools = append(pools, newPool(t, Config{Name: name, MaxSize: 3, Reserved: 1, Group: g}, newFake()))
			}
			var inUse sync.Map
			var wg sync.WaitGroup
			for i := range 12 {
				wg.Go(func() {
					for j := range 20 {
						p := pools[(i+j)%len(pools)]
						l, err := p.Acquire(ctx)
						if !assert.NoError(t, err) {
							return
						}
						assert.Positive(t, l.Slot.Index)
						assert.LessOrEqual(t, l.Slot.Index, 4)
						_, dup := inUse.LoadOrStore(l.Slot.Index, true)
						assert.False(t, dup)
						time.Sleep(time.Millisecond)
						inUse.Delete(l.Slot.Index)
						assert.NoError(t, p.Release(l.ID))
					}
				})
			}
			wg.Wait()
		}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			ctx, cancel := context.WithTimeout(t.Context(), 5*time.Second)
			t.Cleanup(cancel)
			tt.run(t, ctx)
		})
	}
}
