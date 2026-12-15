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

// Observer captures page observations: screenshots scaled by width and accessibility trees compacted to a token budget.
type Observer struct {
	ScreenshotWidth int
	AXTokenBudget   int
}

// Default returns an Observer matching the observation spec: 768px-wide screenshots and ~1k-token AX tree outlines.
func Default() Observer {
	return Observer{ScreenshotWidth: 768, AXTokenBudget: 1000}
}

// Features is a set of lightweight page features used for routing decisions.
type Features struct {
	HasIframe        bool
	HasCanvas        bool
	ShadowRootCount  int
	InteractiveCount int
}

// Result holds the output of a single observation.
type Result struct {
	URL              string
	Title            string
	Screenshot       []byte
	ScreenshotWidth  int
	ScreenshotHeight int
	// ScreenshotScale converts screenshot coordinates to page CSS pixels.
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

// Observe captures an observation from the page referenced by tabCtx.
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

// countShadowRoots fetches the full DOM with pierce enabled so closed shadow roots are counted as well.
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

// AXTree holds the main frame's accessibility tree plus child frame trees keyed by iframe backend node ID.
type AXTree struct {
	Nodes  []*accessibility.Node
	Frames map[cdp.BackendNodeID][]*accessibility.Node
}

// fetchAXTree fetches the accessibility trees of the main frame and same-process child frames; out-of-process iframes remain opaque, which is where a visual executor is needed.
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

// These roles carry no semantic information themselves and simply pass through to their children.
var transparentRoles = map[string]bool{
	"generic": true, "none": true, "presentation": true, "InlineTextBox": true,
	"LineBreak": true, "paragraph": true, "section": true, "LabelText": true,
}

// Outline formats an accessibility tree as a compact indented outline, truncating when tokenBudget is exceeded.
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
		// parentText is the name and value of the nearest emitted ancestor so redundant static text is skipped.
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
					b.WriteString("... (truncated)\n")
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

// estimateTokens roughly estimates token count: ~4 ASCII characters per token, and 1 token per non-ASCII rune.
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

// mergeCancel propagates cancellation and deadlines from ctx onto tabCtx operations.
func mergeCancel(tabCtx, ctx context.Context) (context.Context, context.CancelFunc) {
	merged, cancel := context.WithCancel(tabCtx)
	stop := context.AfterFunc(ctx, cancel)
	return merged, func() {
		stop()
		cancel()
	}
}
