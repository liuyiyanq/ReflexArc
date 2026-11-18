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

// center 返回第一个匹配 selector 且文字包含 text 的元素中心坐标，模拟视觉执行器给出的坐标.
func center(t *testing.T, tab context.Context, selector, text string) *envv1.Action {
	t.Helper()
	js := `(() => {
	  const els = [...document.querySelectorAll(` + "`" + selector + "`" + `)], want = ` + "`" + text + "`" + `;
	  // 先按元素自身文字匹配，再按所在 label 的文字匹配（checkbox、输入框）
	  const el = els.find(e => (e.innerText || '').trim() === want)
	    || els.find(e => (e.labels && [...e.labels].some(l => l.innerText.includes(want))) || want === '');
	  if (!el) return null;
	  const r = el.getBoundingClientRect();
	  return [r.left + r.width / 2, r.top + r.height / 2];
	})()`
	xy, err := chromedp.Run(tab, chromedp.Evaluate[[]float64](js))
	require.NoError(t, err)
	require.Len(t, xy, 2, "找不到 %s %q", selector, text)
	return click(xy[0], xy[1])
}

// TestPage_ShopTasks 只用坐标点击、输入和按键完成 shop-admin 的 3 个任务，再查库核对.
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
			name: "给待发货订单发货",
			run: func(t *testing.T, orderNo string) {
				do(t, goTo(env.URL+"/orders/"+orderNo))
				do(t, center(t, tab, "button", "发货"))
				do(t, center(t, tab, "#confirm-modal button", "确定"))
			},
			check: func(t *testing.T, orderNo string) {
				var status string
				require.NoError(t, db.QueryRowContext(ctx,
					"SELECT status FROM "+env.Schema+".orders WHERE order_no = ?", orderNo).Scan(&status))
				assert.Equal(t, "shipped", status)
			},
		},
		{
			name: "给订单添加备注",
			run: func(t *testing.T, orderNo string) {
				do(t, goTo(env.URL+"/orders/"+orderNo))
				do(t, center(t, tab, "#note-content", ""))
				do(t, typ("客户要求周末送达"))
				do(t, key("Enter"))
			},
			check: func(t *testing.T, orderNo string) {
				var n int
				require.NoError(t, db.QueryRowContext(ctx, "SELECT COUNT(*) FROM "+env.Schema+
					".order_notes WHERE order_no = ? AND content = '客户要求周末送达'", orderNo).Scan(&n))
				assert.Equal(t, 1, n)
			},
		},
		{
			name: "修改通知邮箱并关闭短信通知",
			run: func(t *testing.T, _ string) {
				do(t, goTo(env.URL+"/settings"))
				do(t, center(t, tab, "#notify_email", ""))
				do(t, key("Control+A"))
				do(t, typ("ops@example.com"))
				do(t, center(t, tab, "input[name=notify_sms]", "短信通知"))
				do(t, center(t, tab, "button", "保存设置"))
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
