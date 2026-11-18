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

// fakeBackend 记录调用次数，可以按实例注入失败.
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
		{name: "合法", cfg: Config{Name: "a", MinIdle: 1, MaxSize: 2}, backend: newFake()},
		{name: "backend 为空", cfg: Config{Name: "a", MaxSize: 1}, wantErr: true},
		{name: "max_size 为 0", cfg: Config{Name: "a"}, backend: newFake(), wantErr: true},
		{name: "min_idle 大于 max_size", cfg: Config{Name: "a", MinIdle: 3, MaxSize: 2}, backend: newFake(), wantErr: true},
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

// TestPool_StateMachine 覆盖状态机的全部转移.
func TestPool_StateMachine(t *testing.T) {
	ctx := context.Background()

	t.Run("warming→idle→leased→resetting→idle", func(t *testing.T) {
		b := newFake()
		b.delay = 100 * time.Millisecond
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		eventually(t, func() bool { return countState(p, StateWarming) == 1 }, "预热中")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "预热完成进入空闲")
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		assert.Equal(t, 1, countState(p, StateLeased))
		require.NoError(t, p.Release(l.ID))
		assert.Error(t, l.Ctx.Err(), "归还后租约 context 取消")
		assert.Equal(t, 1, countState(p, StateResetting))
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "回收后回到空闲")
		assert.Equal(t, int64(1), p.Stats().Recycled)
	})

	t.Run("回收连续失败→quarantined→销毁并补位", func(t *testing.T) {
		b := newFake()
		b.failRecycle = func(id int) bool { return id == 1 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, MaxFailures: 3}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.Equal(t, 1, l.Slot.ID)
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return b.isDestroyed(1) }, "实例 1 被销毁")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "补位实例就绪")
		assert.Equal(t, int64(1), p.Stats().Quarantined)
		l2, err := p.Acquire(ctx)
		require.NoError(t, err)
		assert.Equal(t, 2, l2.Slot.ID)
		assert.Equal(t, 1, l2.Slot.Index, "补位实例复用被剔除实例的槽位号")
		b.mu.Lock()
		assert.Equal(t, 3, b.recycled)
		b.mu.Unlock()
	})

	t.Run("回收失败次数未到上限会重试成功", func(t *testing.T) {
		b := newFake()
		var n atomic.Int32
		b.failRecycle = func(int) bool { return n.Add(1) < 3 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, MaxFailures: 3}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "第三次回收成功")
		assert.Equal(t, int64(0), p.Stats().Quarantined)
	})

	t.Run("创建失败→quarantined→重新创建", func(t *testing.T) {
		b := newFake()
		b.failCreate = func(id int) bool { return id == 1 }
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		time.Sleep(500 * time.Millisecond)
		b.mu.Lock()
		assert.Equal(t, 1, b.created, "退避期间不新建")
		b.mu.Unlock()
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "第二个实例就绪")
		assert.True(t, b.isDestroyed(1))
		assert.Equal(t, int64(1), p.Stats().Quarantined)
	})

	t.Run("标记损坏的实例归还后直接剔除", func(t *testing.T) {
		b := newFake()
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1}, b)
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		require.NoError(t, p.MarkBroken(l.ID))
		require.NoError(t, p.Release(l.ID))
		eventually(t, func() bool { return b.isDestroyed(l.Slot.ID) }, "损坏实例被销毁")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "补位")
		b.mu.Lock()
		assert.Equal(t, 0, b.recycled, "损坏实例不走回收")
		b.mu.Unlock()
	})
}

// TestPool_Lease 覆盖心跳续租、Worker 崩溃后租约过期回收、总时长上限.
func TestPool_Lease(t *testing.T) {
	ctx := context.Background()

	t.Run("没有心跳时租约过期，实例自动回到空闲", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, LeaseTTL: 300 * time.Millisecond}, newFake())
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		eventually(t, func() bool { return l.Ctx.Err() != nil }, "租约 context 被取消")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "实例回到空闲")
		assert.Equal(t, int64(1), p.Stats().Expired)
		assert.ErrorIs(t, p.Release(l.ID), ErrLeaseNotFound)
		_, err = p.Heartbeat(l.ID)
		assert.ErrorIs(t, err, ErrLeaseNotFound)
	})

	t.Run("持续心跳时租约不过期", func(t *testing.T) {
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

	t.Run("超过总时长上限即使有心跳也回收", func(t *testing.T) {
		p := newPool(t, Config{MinIdle: 1, MaxSize: 1, LeaseTTL: time.Second, MaxLease: 300 * time.Millisecond}, newFake())
		l, err := p.Acquire(ctx)
		require.NoError(t, err)
		eventually(t, func() bool {
			_, _ = p.Heartbeat(l.ID)
			return l.Ctx.Err() != nil
		}, "达到 MaxLease")
		eventually(t, func() bool { return countState(p, StateIdle) == 1 }, "回到空闲")
	})

	t.Run("旧租约 id 不能操作新租约", func(t *testing.T) {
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
	t.Run("达到上限时等待，超时返回 context 错误", func(t *testing.T) {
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
			t.Fatal("归还后等待者没有拿到实例")
		}
	})

	t.Run("多个等待者时并行预热", func(t *testing.T) {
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
		assert.Less(t, time.Since(start), 900*time.Millisecond, "4 个实例应并行创建")
		assert.Equal(t, 4, countState(p, StateLeased))
	})

	t.Run("并发租用不会把同一实例同时租给两方", func(t *testing.T) {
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
					assert.False(t, dup, "实例 %d 被同时租出", l.Slot.ID)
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
		assert.LessOrEqual(t, total, 3, "实例总数不超过 MaxSize")
	})
}

func Test_createBackoff(t *testing.T) {
	tests := []struct {
		name string
		n    int
		want time.Duration
	}{
		{name: "第一次失败", n: 1, want: time.Second},
		{name: "逐次翻倍", n: 3, want: 4 * time.Second},
		{name: "封顶 30s", n: 6, want: 30 * time.Second},
		{name: "次数很大不溢出", n: 100, want: 30 * time.Second},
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
	eventually(t, func() bool { return countState(p, StateIdle) == 2 }, "预热两个")
	l, err := p.Acquire(context.Background())
	require.NoError(t, err)
	require.NoError(t, p.Close(context.Background()))
	assert.Error(t, l.Ctx.Err())
	for id := 1; id <= 2; id++ {
		assert.True(t, b.isDestroyed(id), "实例 %d 应被销毁", id)
	}
	_, err = p.Acquire(context.Background())
	assert.ErrorIs(t, err, ErrClosed)
	assert.NoError(t, p.Close(context.Background()), "重复关闭")
}
