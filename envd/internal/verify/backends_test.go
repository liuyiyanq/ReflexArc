package verify

import (
	"context"
	"database/sql"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	_ "github.com/go-sql-driver/mysql"
	"github.com/redis/go-redis/v9"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/testutil"
)

// TestMySQL_Query 需要本地 MySQL 和模板 tpl_shop_v1，直接在模板上做只读查询.
func TestMySQL_Query(t *testing.T) {
	dsn := os.Getenv("ENVD_MYSQL_DSN")
	if dsn == "" {
		t.Skip("需要 ENVD_MYSQL_DSN")
	}
	db, err := sql.Open("mysql", dsn)
	require.NoError(t, err)
	t.Cleanup(func() { _ = db.Close() })
	m := MySQL{DB: db, Schema: "tpl_shop_v1"}
	ctx := context.Background()

	tests := []struct {
		name    string
		query   string
		want    [][]string
		wantErr bool
	}{
		{name: "计数", query: "SELECT COUNT(*) FROM orders", want: [][]string{{"400"}}},
		{name: "NULL 和 DECIMAL", query: "SELECT NULL, CAST(25 AS DECIMAL(10,2))", want: [][]string{{"NULL", "25.00"}}},
		{name: "只读事务里写入失败", query: "DELETE FROM orders", wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := m.Query(ctx, tt.query)
			assert.Equal(t, tt.wantErr, err != nil, "err=%v", err)
			if !tt.wantErr {
				assert.Equal(t, tt.want, got)
			}
		})
	}
	var n int
	require.NoError(t, db.QueryRowContext(ctx, "SELECT COUNT(*) FROM tpl_shop_v1.orders").Scan(&n))
	assert.Equal(t, 400, n)
}

// TestRedis_Get 需要本地 Redis，用 db 61 做临时数据.
func TestRedis_Get(t *testing.T) {
	addr := os.Getenv("ENVD_REDIS_ADDR")
	if addr == "" {
		t.Skip("需要 ENVD_REDIS_ADDR")
	}
	c := redis.NewClient(&redis.Options{Addr: addr, DB: 61})
	t.Cleanup(func() { _ = c.FlushDB(context.Background()).Err(); _ = c.Close() })
	ctx := context.Background()
	require.NoError(t, c.HSet(ctx, "h", "f", "v").Err())
	require.NoError(t, c.Set(ctx, "s", "1", 0).Err())

	tests := []struct {
		name, key, field, want string
		wantOK                 bool
	}{
		{name: "哈希字段", key: "h", field: "f", want: "v", wantOK: true},
		{name: "字符串键", key: "s", want: "1", wantOK: true},
		{name: "字段不存在", key: "h", field: "x"},
		{name: "键不存在", key: "nope"},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			v, ok, err := Redis{Client: c}.Get(ctx, tt.key, tt.field)
			require.NoError(t, err)
			assert.Equal(t, tt.wantOK, ok)
			assert.Equal(t, tt.want, v)
		})
	}
}

func TestChrome_Find(t *testing.T) {
	site := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, `<div class="toast">退款申请已提交</div><input id="q" value="蓝色">`)
	}))
	t.Cleanup(site.Close)
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	t.Cleanup(cancel)
	b, err := sandbox.Launch(ctx, sandbox.DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir()),
		strings.TrimPrefix(site.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = b.Close() })
	tab, cancelTab, err := sandbox.AttachPage(ctx, b.CDPURL)
	require.NoError(t, err)
	t.Cleanup(cancelTab)
	require.NoError(t, chromedp.Do(tab, chromedp.Navigate(site.URL+"/orders/1?x=2")))
	page := Chrome{Tab: tab}

	u, err := page.URL(ctx)
	require.NoError(t, err)
	assert.Equal(t, site.URL+"/orders/1?x=2", u)

	tests := []struct {
		name, selector, text string
		want, wantErr        bool
	}{
		{name: "按文字找到", selector: ".toast", text: "已提交", want: true},
		{name: "输入框按值找到", selector: "#q", text: "蓝色", want: true},
		{name: "文字不符", selector: ".toast", text: "已拒绝"},
		{name: "元素不存在", selector: ".error"},
		{name: "选择器不合法", selector: "[[", wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			got, err := page.Find(ctx, tt.selector, tt.text)
			assert.Equal(t, tt.wantErr, err != nil)
			assert.Equal(t, tt.want, got)
		})
	}
}
