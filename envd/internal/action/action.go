// Package action 用 CDP 执行原子浏览器动作，并在动作后等待页面稳定.
package action

import (
	"context"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/chromedp/cdproto/cdp"
	"github.com/chromedp/cdproto/input"
	"github.com/chromedp/cdproto/network"
	"github.com/chromedp/chromedp"
	"github.com/chromedp/chromedp/kb"
	"github.com/pkg/errors"

	"github.com/liuyiyanq/ReflexArc/envd/gen/envv1"
)

// ErrInvalidAction 表示动作参数不合法，由调用方转成 InvalidArgument.
var ErrInvalidAction = errors.New("invalid action")

// MaxWait 是 wait 动作允许的最长时间.
const MaxWait = 10 * time.Second

// Page 在一个已附着的页面上执行动作，并持续统计网络请求以判断页面是否稳定.
type Page struct {
	tab context.Context
	// SettleTimeout 是动作后等待页面稳定的上限，超过后不报错，直接返回
	SettleTimeout time.Duration
	// QuietWindow 是判定稳定所需的网络和 DOM 静默时长
	QuietWindow time.Duration

	mu       sync.Mutex
	inflight map[network.RequestID]struct{}
	lastNet  time.Time
}

// NewPage 包装一个由 sandbox.AttachPage 得到的页面 context.
func NewPage(tab context.Context) (*Page, error) {
	p := &Page{
		tab:           tab,
		SettleTimeout: 5 * time.Second,
		QuietWindow:   300 * time.Millisecond,
		inflight:      map[network.RequestID]struct{}{},
		lastNet:       time.Now(),
	}
	if err := chromedp.Listen(tab, p.onEvent); err != nil {
		return nil, errors.Wrap(err, "listen page events")
	}
	return p, nil
}

func (p *Page) onEvent(ev any) {
	p.mu.Lock()
	defer p.mu.Unlock()
	switch e := ev.(type) {
	case *network.EventRequestWillBeSent:
		p.inflight[e.RequestID] = struct{}{}
	case *network.EventLoadingFinished:
		delete(p.inflight, e.RequestID)
	case *network.EventLoadingFailed:
		delete(p.inflight, e.RequestID)
	default:
		return
	}
	p.lastNet = time.Now()
}

// Do 执行一个动作，然后等页面稳定.
func (p *Page) Do(ctx context.Context, a *envv1.Action) error {
	if a == nil {
		return errors.Wrap(ErrInvalidAction, "action is nil")
	}
	tab, cancel := mergeCancel(p.tab, ctx)
	defer cancel()

	var err error
	switch k := a.GetKind().(type) {
	case *envv1.Action_Click:
		err = chromedp.Do(tab, chromedp.MouseClickXY(k.Click.GetX(), k.Click.GetY()))
	case *envv1.Action_Type:
		err = chromedp.Do(tab, chromedp.Func(func(ctx context.Context, t *chromedp.Target) error {
			_, err := cdp.Call(ctx, t, input.InsertText, input.InsertTextParams{Text: k.Type.GetText()})
			return err
		}))
	case *envv1.Action_Key:
		var keys string
		var mods []chromedp.Modifier
		keys, mods, err = parseKey(k.Key.GetKey())
		if err == nil {
			err = chromedp.Do(tab, chromedp.KeyEvent(keys, chromedp.KeyModifiers(mods...), editCommand(keys, mods)))
		}
	case *envv1.Action_Scroll:
		s := k.Scroll
		err = chromedp.Do(tab, chromedp.Func(func(ctx context.Context, t *chromedp.Target) error {
			_, err := cdp.Call(ctx, t, dispatchWheel, wheelParams{
				Type: "mouseWheel", X: s.GetX(), Y: s.GetY(), DeltaX: s.GetDeltaX(), DeltaY: s.GetDeltaY(),
			})
			return err
		}))
	case *envv1.Action_Goto:
		var target string
		target, err = p.resolveURL(tab, k.Goto.GetUrl())
		if err == nil {
			// 导航失败（如被代理拦截）不算动作错误，页面会显示错误页，交给观测
			_ = chromedp.Do(tab, chromedp.Navigate(target))
		}
	case *envv1.Action_Wait:
		d := time.Duration(k.Wait.GetMs()) * time.Millisecond
		if d < 0 || d > MaxWait {
			return errors.Wrapf(ErrInvalidAction, "wait %v out of range", d)
		}
		select {
		case <-time.After(d):
		case <-ctx.Done():
			return ctx.Err()
		}
		return nil
	default:
		return errors.Wrap(ErrInvalidAction, "empty action")
	}
	if err != nil {
		return err
	}
	return p.settle(ctx, tab)
}

// settle 等到网络无在途请求、DOM 不再变化、文档加载完成，各自静默 QuietWindow；超过 SettleTimeout 就放弃等待.
func (p *Page) settle(ctx context.Context, tab context.Context) error {
	deadline := time.Now().Add(p.SettleTimeout)
	// 给点击触发的导航一点时间发出请求
	time.Sleep(50 * time.Millisecond)
	for time.Now().Before(deadline) {
		if p.networkQuiet() {
			st, err := chromedp.Run(tab, chromedp.Evaluate[domState](domStateJS))
			if err == nil && st.ReadyState == "complete" && st.QuietMs >= float64(p.QuietWindow.Milliseconds()) {
				return nil
			}
		}
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-time.After(50 * time.Millisecond):
		}
	}
	return nil
}

func (p *Page) networkQuiet() bool {
	p.mu.Lock()
	defer p.mu.Unlock()
	return len(p.inflight) == 0 && time.Since(p.lastNet) >= p.QuietWindow
}

type domState struct {
	ReadyState string  `json:"readyState"`
	QuietMs    float64 `json:"quietMs"`
}

// domStateJS 首次调用时在当前文档上挂一个 MutationObserver，之后返回距最近一次 DOM 变化的毫秒数.
const domStateJS = `(() => {
  if (!window.__envdObs) {
    window.__envdLast = performance.now();
    window.__envdObs = new MutationObserver(() => { window.__envdLast = performance.now(); });
    window.__envdObs.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  }
  return {readyState: document.readyState, quietMs: performance.now() - window.__envdLast};
})()`

// resolveURL 把以 / 开头的路径解析到当前页面的源上.
func (p *Page) resolveURL(tab context.Context, raw string) (string, error) {
	if raw == "" {
		return "", errors.Wrap(ErrInvalidAction, "goto url is empty")
	}
	u, err := url.Parse(raw)
	if err != nil {
		return "", errors.Wrapf(ErrInvalidAction, "bad url %q", raw)
	}
	if u.IsAbs() {
		return raw, nil
	}
	cur, err := chromedp.Run(tab, chromedp.Location())
	if err != nil {
		return "", errors.Wrap(err, "current location")
	}
	base, err := url.Parse(cur)
	if err != nil {
		return "", errors.Wrap(err, "parse current location")
	}
	return base.ResolveReference(u).String(), nil
}

// wheelParams 是 Input.dispatchMouseEvent 的滚轮参数；cdproto 的结构体会省略值为 0 的 delta，而 CDP 要求两个都传.
type wheelParams struct {
	Type   string  `json:"type"`
	X      float64 `json:"x"`
	Y      float64 `json:"y"`
	DeltaX float64 `json:"deltaX"`
	DeltaY float64 `json:"deltaY"`
}

var dispatchWheel = cdp.Command[wheelParams, cdp.Empty]{Method: input.CommandDispatchMouseEvent}

// 快捷键对应的编辑命令：macOS 上 Ctrl+A 不是全选，显式带上命令让各平台行为一致
var editCommands = map[string]string{"a": "selectAll", "c": "copy", "x": "cut", "v": "paste", "z": "undo", "y": "redo"}

// editCommand 给 Ctrl / Meta 组合键的 keyDown 事件附上对应的编辑命令.
func editCommand(keys string, mods []chromedp.Modifier) chromedp.KeyOption {
	return func(p *input.DispatchKeyEventParams) {
		cmd, ok := editCommands[keys]
		if !ok || (p.Type != input.DispatchKeyEventTypeKeyDown && p.Type != input.DispatchKeyEventTypeRawKeyDown) {
			return
		}
		for _, m := range mods {
			if m == chromedp.ModifierCtrl || m == chromedp.ModifierMeta {
				p.Commands = []string{cmd}
				return
			}
		}
	}
}

var namedKeys = map[string]string{
	"enter": kb.Enter, "tab": kb.Tab, "backspace": kb.Backspace, "escape": kb.Escape, "esc": kb.Escape,
	"delete": kb.Delete, "arrowup": kb.ArrowUp, "arrowdown": kb.ArrowDown, "arrowleft": kb.ArrowLeft,
	"arrowright": kb.ArrowRight, "home": kb.Home, "end": kb.End, "pageup": kb.PageUp, "pagedown": kb.PageDown,
	"space": " ",
}

var modifierKeys = map[string]chromedp.Modifier{
	"control": chromedp.ModifierCtrl, "ctrl": chromedp.ModifierCtrl, "shift": chromedp.ModifierShift,
	"alt": chromedp.ModifierAlt, "meta": chromedp.ModifierMeta, "cmd": chromedp.ModifierMeta,
}

// parseKey 解析 "Enter"、"Control+A" 这类按键描述.
func parseKey(desc string) (string, []chromedp.Modifier, error) {
	parts := strings.Split(desc, "+")
	var mods []chromedp.Modifier
	for _, m := range parts[:len(parts)-1] {
		mod, ok := modifierKeys[strings.ToLower(strings.TrimSpace(m))]
		if !ok {
			return "", nil, errors.Wrapf(ErrInvalidAction, "unknown modifier %q", m)
		}
		mods = append(mods, mod)
	}
	key := strings.TrimSpace(parts[len(parts)-1])
	if k, ok := namedKeys[strings.ToLower(key)]; ok {
		return k, mods, nil
	}
	if len([]rune(key)) == 1 {
		if len(mods) > 0 {
			key = strings.ToLower(key)
		}
		return key, mods, nil
	}
	return "", nil, errors.Wrapf(ErrInvalidAction, "unknown key %q", desc)
}

// mergeCancel 让 tab 上的操作也受 ctx 的取消和超时约束.
func mergeCancel(tab, ctx context.Context) (context.Context, context.CancelFunc) {
	merged, cancel := context.WithCancel(tab)
	stop := context.AfterFunc(ctx, cancel)
	return merged, func() {
		stop()
		cancel()
	}
}
