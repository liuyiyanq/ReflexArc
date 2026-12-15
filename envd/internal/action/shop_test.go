package action

import (
	"context"
	"database/sql"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	_ "github.com/go-sql-driver/mysql"
	"github.com/redis/go-redis/v9"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
	"github.com/liuyiyanq/ReflexArc/envd/internal/reset"
	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/testutil"
)

// center returns the center coordinates of the first element matching selector and text, simulating a visual executor's click target.
func center(t *testing.T, tab context.Context, selector, text string) *envv1.Action {
	t.Helper()
	js := `(() => {
	  const els = [...document.querySelectorAll(` + "`" + selector + "`" + `)], want = ` + "`" + text + "`" + `;
	  // Match by the element's own text first, then by its label text (for checkboxes and inputs).
	  const el = els.find(e => (e.innerText || '').trim() === want)
	    || els.find(e => (e.labels && [...e.labels].some(l => l.innerText.includes(want))) || want === '');
	  if (!el) return null;
	  const r = el.getBoundingClientRect();
	  return [r.left + r.width / 2, r.top + r.height / 2];
	})()`
	xy, err := chromedp.Run(tab, chromedp.Evaluate[[]float64](js))
	require.NoError(t, err)
	require.Len(t, xy, 2, "element not found: %s %q", selector, text)
	return click(xy[0], xy[1])
}

// TestPage_ShopTasks completes 3 shop-admin tasks using only coordinate clicks, typing, and keys, then verifies state in the database.
func TestPage_ShopTasks(t *testing.T) {
	env := testutil.Shop(t)
	ctx, cancel := context.WithTimeout(context.Background(), 120*time.Second)
	t.Cleanup(cancel)

	db, err := sql.Open("mysql", env.MySQLDSN)
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })
	r, err := reset.New(ctx, db, &redis.Options{Addr: env.RedisAddr}, "tpl_shop_v1")
	require.NoError(t, err)
	inst := reset.Instance{Schema: env.Schema, RedisDB: env.RedisDB, AppURL: env.URL, ResetToken: env.Token}
	require.NoError(t, r.Prepare(ctx, inst))
	rdb := redis.NewClient(&redis.Options{Addr: env.RedisAddr, DB: env.RedisDB})
	t.Cleanup(func() { _ = rdb.Close() })

	b, err := sandbox.Launch(ctx, sandbox.DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir()),
		strings.TrimPrefix(env.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = b.Close() })
	tab, cancelTab, err := sandbox.AttachPage(ctx, b.CDPURL)
	require.NoError(t, err)
	t.Cleanup(cancelTab)
	p, err := NewPage(tab)
	require.NoError(t, err)
	do := func(t *testing.T, a *envv1.Action) { require.NoError(t, p.Do(ctx, a)) }

	tests := []struct {
		name  string
		run   func(t *testing.T, orderNo string)
		check func(t *testing.T, orderNo string)
	}{
		{
			name: "ship a paid order",
			run: func(t *testing.T, orderNo string) {
				do(t, goTo(env.URL+"/orders/"+orderNo))
				do(t, center(t, tab, "form[action$='/ship'] button", ""))
				do(t, center(t, tab, "#confirm-modal #confirm-ok", ""))
			},
			check: func(t *testing.T, orderNo string) {
				var status string
				require.NoError(t, db.QueryRowContext(ctx,
					"SELECT status FROM "+env.Schema+".orders WHERE order_no = ?", orderNo).Scan(&status))
				assert.Equal(t, "shipped", status)
			},
		},
		{
			name: "add an order note",
			run: func(t *testing.T, orderNo string) {
				do(t, goTo(env.URL+"/orders/"+orderNo))
				do(t, center(t, tab, "#note-content", ""))
				do(t, typ("Customer requested weekend delivery"))
				do(t, key("Enter"))
			},
			check: func(t *testing.T, orderNo string) {
				var n int
				require.NoError(t, db.QueryRowContext(ctx, "SELECT COUNT(*) FROM "+env.Schema+
					".order_notes WHERE order_no = ? AND content = 'Customer requested weekend delivery'", orderNo).Scan(&n))
				assert.Equal(t, 1, n)
			},
		},
		{
			name: "update notification email and disable SMS notifications",
			run: func(t *testing.T, _ string) {
				do(t, goTo(env.URL+"/settings"))
				do(t, center(t, tab, "#notify_email", ""))
				do(t, key("Control+A"))
				do(t, typ("ops@example.com"))
				do(t, center(t, tab, "input[name=notify_sms]", ""))
				do(t, center(t, tab, "form[action='/settings'] button[type=submit]", ""))
			},
			check: func(t *testing.T, _ string) {
				got, err := rdb.HGetAll(ctx, "shop:settings").Result()
				require.NoError(t, err)
				assert.Equal(t, "ops@example.com", got["notify_email"])
				assert.Equal(t, "0", got["notify_sms"])
				assert.Equal(t, "1", got["notify_app"])
			},
		},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			_, err := r.Reset(ctx, inst, 1, time.Date(2026, 3, 11, 10, 0, 0, 0, time.UTC))
			require.NoError(t, err)
			var orderNo string
			require.NoError(t, db.QueryRowContext(ctx, "SELECT order_no FROM "+env.Schema+
				".orders WHERE status = 'paid' ORDER BY order_no LIMIT 1").Scan(&orderNo))
			tt.run(t, orderNo)
			tt.check(t, orderNo)
		})
	}
}
