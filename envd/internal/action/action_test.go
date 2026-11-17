package action

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"

	"github.com/chromedp/chromedp"
	"github.com/stretchr/testify/assert"
	"github.com/stretchr/testify/require"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
	"github.com/liuyiyanq/ReflexArc/envd/internal/sandbox"
	"github.com/liuyiyanq/ReflexArc/envd/internal/testutil"
)

const formPage = `<!doctype html><meta charset="utf-8"><title>表单</title>
<body style="margin:0">
<form method="post" action="/submit">
  <input id="name" name="name" style="position:absolute;left:100px;top:100px;width:200px;height:30px">
  <button id="go" style="position:absolute;left:100px;top:150px;width:100px;height:30px">提交</button>
</form>
<button id="slow" style="position:absolute;left:300px;top:150px;width:100px;height:30px"
  onclick="fetch('/slow').then(r => r.text()).then(t => { document.getElementById('out').textContent = t; })">加载</button>
<div id="out" style="position:absolute;left:100px;top:200px"></div>
<div style="height:3000px"></div>
</body>`

func newSite(t *testing.T) *httptest.Server {
	t.Helper()
	mux := http.NewServeMux()
	html := func(w http.ResponseWriter, s string) {
		w.Header().Set("Content-Type", "text/html; charset=utf-8")
		_, _ = io.WriteString(w, s)
	}
	mux.HandleFunc("/form", func(w http.ResponseWriter, _ *http.Request) { html(w, formPage) })
	mux.HandleFunc("/submit", func(w http.ResponseWriter, r *http.Request) {
		_ = r.ParseForm()
		time.Sleep(400 * time.Millisecond) // 比静默窗口长，确认会等到导航完成
		html(w, "<title>结果</title><p id=r>收到："+r.PostForm.Get("name")+"</p>")
	})
	mux.HandleFunc("/slow", func(w http.ResponseWriter, _ *http.Request) {
		time.Sleep(600 * time.Millisecond)
		_, _ = io.WriteString(w, "数据已加载")
	})
	srv := httptest.NewServer(mux)
	t.Cleanup(srv.Close)
	return srv
}

func click(x, y float64) *envv1.Action {
	return &envv1.Action{Kind: &envv1.Action_Click{Click: &envv1.Click{X: x, Y: y}}}
}

func typ(s string) *envv1.Action {
	return &envv1.Action{Kind: &envv1.Action_Type{Type: &envv1.Type{Text: s}}}
}

func key(k string) *envv1.Action {
	return &envv1.Action{Kind: &envv1.Action_Key{Key: &envv1.Key{Key: k}}}
}

func goTo(u string) *envv1.Action {
	return &envv1.Action{Kind: &envv1.Action_Goto{Goto: &envv1.Goto{Url: u}}}
}

func TestPage_Do(t *testing.T) {
	site := newSite(t)
	ctx, cancel := context.WithTimeout(context.Background(), 90*time.Second)
	t.Cleanup(cancel)
	b, err := sandbox.Launch(ctx, sandbox.DefaultLaunchConfig(testutil.ChromePath(t), t.TempDir()),
		strings.TrimPrefix(site.URL, "http://"))
	require.NoError(t, err)
	t.Cleanup(func() { _ = b.Close() })
	tab, cancelTab, err := sandbox.AttachPage(ctx, b.CDPURL)
	require.NoError(t, err)
	t.Cleanup(cancelTab)
	p, err := NewPage(tab)
	require.NoError(t, err)

	eval := func(t *testing.T, js string) string {
		v, err := chromedp.Run(tab, chromedp.Evaluate[string](js))
		require.NoError(t, err)
		return v
	}

	tests := []struct {
		name    string
		actions []*envv1.Action
		check   func(t *testing.T)
		wantErr bool
	}{
		{
			name:    "goto 相对路径",
			actions: []*envv1.Action{goTo(site.URL + "/"), goTo("/form")},
			check:   func(t *testing.T) { assert.Equal(t, "表单", eval(t, "document.title")) },
		},
		{
			name:    "点击输入框后输入中文，再点提交，等到导航完成",
			actions: []*envv1.Action{goTo("/form"), click(150, 115), typ("蓝色马克杯"), click(150, 165)},
			check: func(t *testing.T) {
				assert.Equal(t, "收到：蓝色马克杯", eval(t, "document.getElementById('r').textContent"))
			},
		},
		{
			name:    "回车提交",
			actions: []*envv1.Action{goTo("/form"), click(150, 115), typ("abc"), key("Enter")},
			check: func(t *testing.T) {
				assert.Equal(t, "收到：abc", eval(t, "document.getElementById('r').textContent"))
			},
		},
		{
			name:    "全选后删除",
			actions: []*envv1.Action{goTo("/form"), click(150, 115), typ("abc"), key("Control+A"), key("Backspace")},
			check:   func(t *testing.T) { assert.Equal(t, "", eval(t, "document.getElementById('name').value")) },
		},
		{
			name:    "点击后等异步请求返回、DOM 更新",
			actions: []*envv1.Action{goTo("/form"), click(350, 165)},
			check: func(t *testing.T) {
				assert.Equal(t, "数据已加载", eval(t, "document.getElementById('out').textContent"))
			},
		},
		{
			name: "滚动",
			actions: []*envv1.Action{
				goTo("/form"),
				{Kind: &envv1.Action_Scroll{Scroll: &envv1.Scroll{X: 640, Y: 400, DeltaY: 500}}},
			},
			check: func(t *testing.T) { assert.Equal(t, "500", eval(t, "String(window.scrollY)")) },
		},
		{
			name:    "wait",
			actions: []*envv1.Action{{Kind: &envv1.Action_Wait{Wait: &envv1.Wait{Ms: 100}}}},
		},
		{
			name:    "wait 超过上限",
			actions: []*envv1.Action{{Kind: &envv1.Action_Wait{Wait: &envv1.Wait{Ms: 60000}}}},
			wantErr: true,
		},
		{name: "未知按键", actions: []*envv1.Action{key("Hyper+Q")}, wantErr: true},
		{name: "空动作", actions: []*envv1.Action{{}}, wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			var err error
			for _, a := range tt.actions {
				if err = p.Do(ctx, a); err != nil {
					break
				}
			}
			assert.Equal(t, tt.wantErr, err != nil, "err=%v", err)
			if tt.wantErr {
				assert.ErrorIs(t, err, ErrInvalidAction)
			}
			if tt.check != nil {
				tt.check(t)
			}
		})
	}
}

func Test_parseKey(t *testing.T) {
	tests := []struct {
		desc     string
		wantKeys string
		wantMods int
		wantErr  bool
	}{
		{desc: "Enter", wantKeys: "\r"},
		{desc: "Control+A", wantKeys: "a", wantMods: 1},
		{desc: "Ctrl+Shift+Z", wantKeys: "z", wantMods: 2},
		{desc: "x", wantKeys: "x"},
		{desc: "Space", wantKeys: " "},
		{desc: "Hyper+Q", wantErr: true},
		{desc: "F13", wantErr: true},
	}
	for _, tt := range tests {
		t.Run(tt.desc, func(t *testing.T) {
			keys, mods, err := parseKey(tt.desc)
			assert.Equal(t, tt.wantErr, err != nil)
			assert.Equal(t, tt.wantKeys, keys)
			assert.Len(t, mods, tt.wantMods)
		})
	}
}
