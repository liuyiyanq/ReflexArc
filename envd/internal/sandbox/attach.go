package sandbox

import (
	"context"
	"time"

	"github.com/chromedp/cdproto/browser"
	"github.com/chromedp/cdproto/cdp"
	"github.com/chromedp/cdproto/target"
	"github.com/chromedp/chromedp"
	"github.com/chromedp/chromedp/remote"
	"github.com/pkg/errors"
)

// AttachPage 通过 CDP 连到浏览器，附着到当前的第一个页面标签；返回的 context 用于 chromedp.Run.
// 执行器可能自己开新标签，envd 始终观测和操作第一个页面，保证所有角色看到同一个页面.
func AttachPage(ctx context.Context, cdpURL string) (context.Context, context.CancelFunc, error) {
	allocCtx, cancelAlloc := remote.NewAllocator(ctx, cdpURL)
	browserCtx, cancelBrowser := chromedp.NewContext(allocCtx)
	cancel := func() {
		cancelBrowser()
		cancelAlloc()
	}

	var pageID target.ID
	deadline := time.Now().Add(5 * time.Second)
	for pageID == "" {
		targets, err := chromedp.Targets(browserCtx)
		if err != nil {
			cancel()
			return nil, nil, errors.Wrap(err, "list targets")
		}
		for _, t := range targets {
			if t.Type == "page" {
				pageID = t.TargetID
				break
			}
		}
		if pageID == "" {
			if time.Now().After(deadline) {
				cancel()
				return nil, nil, errors.New("no page target")
			}
			time.Sleep(50 * time.Millisecond)
		}
	}
	// 断开时只 detach，不关闭标签页：页面属于沙箱，不属于这次附着
	tabCtx, cancelTab := chromedp.NewContext(browserCtx, chromedp.WithTargetID(pageID), chromedp.WithDetachOnCancel())
	// 先在 tabCtx 上跑一次完成附着；之后调用方从它派生带超时的 context 不会影响附着本身
	if err := chromedp.Do(tabCtx); err != nil {
		cancelTab()
		cancel()
		return nil, nil, errors.Wrap(err, "attach page")
	}
	return tabCtx, func() {
		cancelTab()
		cancel()
	}, nil
}

// fitViewport 调整窗口，使页面可视区正好是 width×height.
// headless 下 --window-size 是整个窗口的大小，可视区会小一截，所以按实测差值放大窗口.
func fitViewport(ctx context.Context, cdpURL string, width, height int) error {
	tab, cancel, err := AttachPage(ctx, cdpURL)
	if err != nil {
		return err
	}
	defer cancel()
	_, err = chromedp.Run(tab, func(ctx context.Context, t *chromedp.Target) (struct{}, error) {
		for i := 0; i < 3; i++ {
			inner, err := chromedp.Evaluate[[]int64](`[window.innerWidth, window.innerHeight]`)(ctx, t)
			if err != nil {
				return struct{}{}, err
			}
			dw, dh := int64(width)-inner[0], int64(height)-inner[1]
			if dw == 0 && dh == 0 {
				return struct{}{}, nil
			}
			w, err := cdp.Call(ctx, t, browser.GetWindowForTarget, browser.GetWindowForTargetParams{})
			if err != nil {
				return struct{}{}, err
			}
			bounds := &browser.Bounds{Width: w.Bounds.Width + dw, Height: w.Bounds.Height + dh}
			if _, err := cdp.Call(ctx, t, browser.SetWindowBounds,
				browser.SetWindowBoundsParams{WindowID: w.WindowID, Bounds: bounds}); err != nil {
				return struct{}{}, err
			}
			time.Sleep(50 * time.Millisecond)
		}
		return struct{}{}, errors.Errorf("viewport not %dx%d after resizing", width, height)
	})
	return errors.Wrap(err, "fit viewport")
}
