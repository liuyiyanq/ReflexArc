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

// AttachPage connects to the browser over CDP and attaches to the first page tab; the returned context can be used with chromedp.Run.
// Executors may open new tabs on their own; envd always observes and acts on the first page so every component sees the same page.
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
	// Detach rather than close the tab on cancel: the page belongs to the sandbox, not this attachment.
	tabCtx, cancelTab := chromedp.NewContext(browserCtx, chromedp.WithTargetID(pageID), chromedp.WithDetachOnCancel())
	// Run once on tabCtx to complete attachment so later derived contexts with timeouts do not disrupt the attachment itself.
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

// fitViewport resizes the window so the page viewport is exactly width x height.
// Under headless mode, --window-size sets outer window bounds so the viewport is slightly smaller; expand by the measured delta.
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
