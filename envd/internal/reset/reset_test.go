package reset

import (
	"context"
	"database/sql"
	"net/http"
	"net/http/httptest"
	"os"
	"sort"
	"sync"
	"testing"
	"time"

	_ "github.com/go-sql-driver/mysql"
	"github.com/redis/go-redis/v9"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"
)

const template = "tpl_shop_v1"

// fakeApp simulates an app's /__reset and /__health endpoints and records received reset parameters.
type fakeApp struct {
	mu      sync.Mutex
	query   string
	token   string
	healthy bool
}

func (a *fakeApp) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	a.mu.Lock()
	defer a.mu.Unlock()
	switch r.URL.Path {
	case "/__reset":
		a.query, a.token = r.URL.RawQuery, r.Header.Get("X-Reset-Token")
	case "/__health":
		if !a.healthy {
			w.WriteHeader(http.StatusServiceUnavailable)
		}
	default:
		w.WriteHeader(http.StatusNotFound)
	}
}

// setup requires MySQL and Redis started via `make dev-up` and the template built via `python -m shop_admin build-template`.
func setup(t *testing.T) (*Resetter, *sql.DB, Instance, *fakeApp, *redis.Client) {
	t.Helper()
	dsn, addr := os.Getenv("ENVD_MYSQL_DSN"), os.Getenv("ENVD_REDIS_ADDR")
	if dsn == "" || addr == "" {
		t.Skip("ENVD_MYSQL_DSN and ENVD_REDIS_ADDR are required")
	}
	db, err := sql.Open("mysql", dsn)
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })
	ctx := context.Background()
	r, err := New(ctx, db, &redis.Options{Addr: addr}, template)
	require.NoError(t, err)

	app := &fakeApp{healthy: true}
	srv := httptest.NewServer(app)
	t.Cleanup(srv.Close)
	inst := Instance{Schema: "env_test_reset", RedisDB: 63, AppURL: srv.URL, ResetToken: "tok"}
	require.NoError(t, r.Prepare(ctx, inst))
	t.Cleanup(func() { _ = r.Drop(context.Background(), inst) })
	rdb := redis.NewClient(&redis.Options{Addr: addr, DB: inst.RedisDB})
	t.Cleanup(func() { _ = rdb.Close() })
	return r, db, inst, app, rdb
}

func TestResetter_Reset(t *testing.T) {
	r, db, inst, app, rdb := setup(t)
	ctx := context.Background()
	now := time.Date(2026, 3, 11, 10, 0, 0, 0, time.UTC)

	want, err := r.Checksums(ctx, template)
	require.NoError(t, err)

	tests := []struct {
		name  string
		dirty func(t *testing.T)
	}{
		{name: "initial reset on empty schema", dirty: func(t *testing.T) {}},
		{name: "reset after mutating DB and Redis", dirty: func(t *testing.T) {
			_, err := db.ExecContext(ctx, "UPDATE env_test_reset.orders SET status = 'cancelled'")
			require.NoError(t, err)
			_, err = db.ExecContext(ctx, "INSERT INTO env_test_reset.order_notes (order_no, content, created_at) VALUES ('x', 'y', NOW())")
			require.NoError(t, err)
			require.NoError(t, rdb.HSet(ctx, "shop:settings", "notify_email", "changed@example.com").Err())
			require.NoError(t, rdb.Set(ctx, "stray", "1", 0).Err())
		}},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			tt.dirty(t)
			_, err := r.Reset(ctx, inst, 42, now)
			require.NoError(t, err)

			got, err := r.Checksums(ctx, inst.Schema)
			require.NoError(t, err)
			assert.Equal(t, want, got)

			settings, err := rdb.HGetAll(ctx, "shop:settings").Result()
			require.NoError(t, err)
			assert.Equal(t, "service@yuejia.example.com", settings["notify_email"])
			keys, err := rdb.Keys(ctx, "*").Result()
			require.NoError(t, err)
			assert.Equal(t, []string{"shop:settings"}, keys)

			assert.Equal(t, "now=2026-03-11T10%3A00%3A00&seed=42", app.query)
			assert.Equal(t, "tok", app.token)
			assert.NoError(t, r.Ready(ctx, inst, ""))
		})
	}
}

func TestResetter_Ready(t *testing.T) {
	r, _, inst, app, _ := setup(t)
	ctx := context.Background()
	_, err := r.Reset(ctx, inst, 1, time.Now())
	require.NoError(t, err)

	tests := []struct {
		name    string
		healthy bool
		cdp     string
		wantErr bool
	}{
		{name: "all healthy", healthy: true},
		{name: "app unhealthy", healthy: false, wantErr: true},
		{name: "CDP unreachable", healthy: true, cdp: "http://127.0.0.1:1", wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			app.mu.Lock()
			app.healthy = tt.healthy
			app.mu.Unlock()
			assert.Equal(t, tt.wantErr, r.Ready(ctx, inst, tt.cdp) != nil)
		})
	}
}

// TestResetter_ResetLatency runs N consecutive resets and logs P50/P99 latency as a baseline.
func TestResetter_ResetLatency(t *testing.T) {
	r, _, inst, _, _ := setup(t)
	ctx := context.Background()
	const n = 100
	totals := make([]time.Duration, 0, n)
	mysqlTimes := make([]time.Duration, 0, n)
	for i := 0; i < n; i++ {
		tm, err := r.Reset(ctx, inst, int64(i), time.Now())
		require.NoError(t, err)
		totals = append(totals, tm.Total)
		mysqlTimes = append(mysqlTimes, tm.MySQL)
	}
	p := func(ds []time.Duration, q float64) time.Duration {
		s := append([]time.Duration(nil), ds...)
		sort.Slice(s, func(i, j int) bool { return s[i] < s[j] })
		return s[int(q*float64(len(s)-1))]
	}
	t.Logf("reset x%d: total P50=%v P99=%v; mysql P50=%v P99=%v",
		n, p(totals, 0.5), p(totals, 0.99), p(mysqlTimes, 0.5), p(mysqlTimes, 0.99))
}
