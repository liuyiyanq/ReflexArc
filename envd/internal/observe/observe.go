package observe

import (
	"context"
	"encoding/json"
	"fmt"
	"strings"
	"unicode/utf8"

	"github.com/chromedp/cdproto/accessibility"
	"github.com/chromedp/cdproto/cdp"
	"github.com/chromedp/cdproto/dom"
	"github.com/chromedp/cdproto/page"
	"github.com/chromedp/chromedp"
	"github.com/pkg/errors"
)

// Observer 采集观测：截图按宽度缩放，无障碍树精简成有 token 上限的大纲.
type Observer struct {
	ScreenshotWidth int
	AXTokenBudget   int
}

// Default 返回与观测规格一致的 Observer：截图宽 768，无障碍树大纲约 1k token.
func Default() Observer {
	return Observer{ScreenshotWidth: 768, AXTokenBudget: 1000}
}

// Features 是一组便宜的页面特征，路由判断用.
type Features struct {
	HasIframe        bool
	HasCanvas        bool
	ShadowRootCount  int
	InteractiveCount int
}

// Result 是一次观测的结果.
type Result struct {
	URL              string
	Title            string
	Screenshot       []byte
	ScreenshotWidth  int
	ScreenshotHeight int
	// ScreenshotScale 是截图坐标到页面 CSS 像素的换算比例
	ScreenshotScale float64
	AXTree          string
	Features        Features
}

const pageInfoJS = `(() => {
  const visible = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const sel = 'a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[onclick],[contenteditable=true]';
  return {
    url: location.href,
    title: document.title,
    width: window.innerWidth,
    height: window.innerHeight,
    iframes: document.querySelectorAll('iframe,frame').length,
    canvases: [...document.querySelectorAll('canvas')].filter(visible).length,
    interactive: [...document.querySelectorAll(sel)].filter(visible).length,
  };
})()`

type pageInfo struct {
	URL         string  `json:"url"`
	Title       string  `json:"title"`
	Width       float64 `json:"width"`
	Height      float64 `json:"height"`
	Iframes     int     `json:"iframes"`
	Canvases    int     `json:"canvases"`
	Interactive int     `json:"interactive"`
}

// Observe 对 tabCtx 指向的页面做一次观测.
func (o Observer) Observe(ctx context.Context, tabCtx context.Context) (*Result, error) {
	if o.ScreenshotWidth <= 0 {
		return nil, errors.New("screenshot width must be positive")
	}
	tabCtx, cancel := mergeCancel(tabCtx, ctx)
	defer cancel()

	info, err := chromedp.Run(tabCtx, chromedp.Evaluate[pageInfo](pageInfoJS))
	if err != nil {
		return nil, errors.Wrap(err, "page info")
	}
	scale := float64(o.ScreenshotWidth) / info.Width
	shot, err := chromedp.Run(tabCtx, func(ctx context.Context, t *chromedp.Target) ([]byte, error) {
		r, err := cdp.Call(ctx, t, page.CaptureScreenshot, page.CaptureScreenshotParams{
			Format: page.CaptureScreenshotFormatPng,
			Clip:   &page.Viewport{X: 0, Y: 0, Width: info.Width, Height: info.Height, Scale: scale},
		})
		return r.Data, err
	})
	if err != nil {
		return nil, errors.Wrap(err, "screenshot")
	}
	shadowRoots, err := chromedp.Run(tabCtx, countShadowRoots)
	if err != nil {
		return nil, errors.Wrap(err, "count shadow roots")
	}
	ax, err := chromedp.Run(tabCtx, fetchAXTree)
	if err != nil {
		return nil, errors.Wrap(err, "ax tree")
	}

	return &Result{
		URL:              info.URL,
		Title:            info.Title,
		Screenshot:       shot,
		ScreenshotWidth:  o.ScreenshotWidth,
		ScreenshotHeight: int(info.Height*scale + 0.5),
		ScreenshotScale:  1 / scale,
		AXTree:           Outline(ax, o.AXTokenBudget),
		Features: Features{
			HasIframe:        info.Iframes > 0,
			HasCanvas:        info.Canvases > 0,
			ShadowRootCount:  shadowRoots,
			InteractiveCount: info.Interactive,
		},
	}, nil
}

// countShadowRoots 用 pierce 模式取整棵 DOM，封闭的 shadow root 也能数到.
func countShadowRoots(ctx context.Context, t *chromedp.Target) (int, error) {
	depth, pierce := int64(-1), true
	r, err := cdp.Call(ctx, t, dom.GetDocument, dom.GetDocumentParams{Depth: &depth, Pierce: &pierce})
	if err != nil {
		return 0, err
	}
	var walk func(n *cdp.Node) int
	walk = func(n *cdp.Node) int {
		if n == nil {
			return 0
		}
		c := 0
		for _, s := range n.ShadowRoots {
			if s.ShadowRootType != cdp.ShadowRootTypeUserAgent {
				c++
			}
			c += walk(s)
		}
		for _, ch := range n.Children {
			c += walk(ch)
		}
		return c + walk(n.ContentDocument)
	}
	return walk(r.Root), nil
}

// AXTree 是主框架的无障碍树，以及按 iframe 元素（backend node id）挂接的子框架无障碍树.
type AXTree struct {
	Nodes  []*accessibility.Node
	Frames map[cdp.BackendNodeID][]*accessibility.Node
}

// fetchAXTree 取主框架和同进程子框架的无障碍树；跨进程 iframe 取不到时保持不透明，这正是需要视觉执行器的场景.
func fetchAXTree(ctx context.Context, t *chromedp.Target) (AXTree, error) {
	main, err := cdp.Call(ctx, t, accessibility.GetFullAXTree, accessibility.GetFullAXTreeParams{})
	if err != nil {
		return AXTree{}, err
	}
	tree := AXTree{Nodes: main.Nodes, Frames: map[cdp.BackendNodeID][]*accessibility.Node{}}
	ft, err := cdp.Call(ctx, t, page.GetFrameTree, cdp.Empty{})
	if err != nil {
		return AXTree{}, err
	}
	var visit func(f *page.FrameTree)
	visit = func(f *page.FrameTree) {
		for _, child := range f.ChildFrames {
			owner, err := cdp.Call(ctx, t, dom.GetFrameOwner, dom.GetFrameOwnerParams{FrameID: child.Frame.ID})
			if err == nil {
				sub, err := cdp.Call(ctx, t, accessibility.GetFullAXTree, accessibility.GetFullAXTreeParams{FrameID: child.Frame.ID})
				if err == nil {
					tree.Frames[owner.BackendNodeID] = sub.Nodes
				}
			}
			visit(child)
		}
	}
	visit(ft.FrameTree)
	return tree, nil
}

// 这些角色本身不携带信息，只展开子节点
var transparentRoles = map[string]bool{
	"generic": true, "none": true, "presentation": true, "InlineTextBox": true,
	"LineBreak": true, "paragraph": true, "section": true, "LabelText": true,
}

// Outline 把无障碍树精简成缩进大纲，超过 tokenBudget 时截断.
func Outline(tree AXTree, tokenBudget int) string {
	var b strings.Builder
	used := 0
	truncated := false

	var walkTree func(nodes []*accessibility.Node, depth int)
	walkTree = func(nodes []*accessibility.Node, depth int) {
		byID := make(map[accessibility.NodeID]*accessibility.Node, len(nodes))
		var root *accessibility.Node
		for _, n := range nodes {
			byID[n.NodeID] = n
			if root == nil && n.ParentID == "" {
				root = n
			}
		}
		// parentText 是最近一个已输出祖先的名称和值，内容被它覆盖的纯文本不再重复输出
		var walk func(n *accessibility.Node, depth int, parentText string)
		walk = func(n *accessibility.Node, depth int, parentText string) {
			if truncated {
				return
			}
			role := valueString(n.Role)
			name := strings.Join(strings.Fields(valueString(n.Name)), " ")
			value := strings.TrimSpace(valueString(n.Value))
			childDepth, childText := depth, parentText
			emit := !n.Ignored && !transparentRoles[role] && role != "RootWebArea" && role != "WebArea"
			if role == "StaticText" && (name == "" || strings.Contains(parentText, name)) {
				emit = false
			}
			if emit {
				line := strings.Repeat("  ", depth) + role
				if name != "" {
					line += fmt.Sprintf(" %q", name)
				}
				if value != "" {
					line += fmt.Sprintf(" value=%q", value)
				}
				line += states(n)
				cost := estimateTokens(line) + 1
				if used+cost > tokenBudget {
					b.WriteString("…（已截断）\n")
					truncated = true
					return
				}
				used += cost
				b.WriteString(line)
				b.WriteByte('\n')
				childDepth, childText = depth+1, name+"\n"+value
			}
			if sub, ok := tree.Frames[n.BackendDOMNodeID]; ok && role == "Iframe" {
				walkTree(sub, childDepth)
			}
			for _, id := range n.ChildIDs {
				if c := byID[id]; c != nil {
					walk(c, childDepth, childText)
				}
			}
		}
		if root != nil {
			walk(root, depth, "")
		}
	}
	walkTree(tree.Nodes, 0)
	return b.String()
}

func states(n *accessibility.Node) string {
	var out []string
	for _, p := range n.Properties {
		v := valueString(p.Value)
		switch string(p.Name) {
		case "checked", "selected", "expanded", "pressed":
			if v == "true" || v == "mixed" {
				out = append(out, string(p.Name))
			}
		case "disabled", "focused", "required":
			if v == "true" {
				out = append(out, string(p.Name))
			}
		}
	}
	if len(out) == 0 {
		return ""
	}
	return " [" + strings.Join(out, ",") + "]"
}

func valueString(v *accessibility.Value) string {
	if v == nil || len(v.Value) == 0 {
		return ""
	}
	var str string
	if err := json.Unmarshal(v.Value, &str); err == nil {
		return str
	}
	return string(v.Value)
}

// estimateTokens 粗估 token 数：ASCII 约 4 个字符一个 token，其他字符（中文）按一个字一个 token.
func estimateTokens(s string) int {
	ascii, other := 0, 0
	for _, r := range s {
		if r < utf8.RuneSelf {
			ascii++
		} else {
			other++
		}
	}
	return ascii/4 + other
}

// mergeCancel 让 tabCtx 上的操作也受 ctx 的取消和超时约束.
func mergeCancel(tabCtx, ctx context.Context) (context.Context, context.CancelFunc) {
	merged, cancel := context.WithCancel(tabCtx)
	stop := context.AfterFunc(ctx, cancel)
	return merged, func() {
		stop()
		cancel()
	}
}
