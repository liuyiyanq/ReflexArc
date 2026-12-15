"""envd smoke test: run Reset -> Observe -> Step -> Verify -> Release via the Python stub.

Connects directly to the sandbox browser over cdp_url with Playwright to click buttons,
simulating the path taken by DOM-based executors.
Usage: run `make envd-run` first, then `make envd-smoke`.
"""

import sys
import time

import grpc
from playwright.sync_api import sync_playwright

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

ADDR = "127.0.0.1:50051"
TASK = "shop.order.ship_oldest_003"
ORDER = "20260304-0001"


def check(cond: bool, msg: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        sys.exit(1)


def milestones(obs: pb.Observation) -> dict[str, bool]:
    return {m.id: m.reached for m in obs.milestones}


def main() -> None:
    stub = env_pb2_grpc.EnvServiceStub(grpc.insecure_channel(ADDR))

    t0 = time.monotonic()
    env = stub.Reset(pb.ResetRequest(task_id=TASK, seed=7), timeout=120)
    print(f"Reset {time.monotonic() - t0:.2f}s env_id={env.env_id}")
    check(env.cdp_url.startswith("ws://127.0.0.1:"), "returned cdp_url")

    obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
    print(f"Observe url={obs.url} title={obs.title}")
    check(obs.url.endswith("/orders"), "start page is orders list")
    check(obs.screenshot_width == 768 and obs.screenshot[:4] == b"\x89PNG", "screenshot is 768px-wide PNG")
    check(obs.features.interactive_count > 0, f"{obs.features.interactive_count} interactive elements")
    check('heading "Orders"' in obs.ax_tree, "accessibility tree contains page heading")
    check(not milestones(obs)["open_order"], "milestone not yet reached")
    check(not stub.Verify(pb.VerifyRequest(env_id=env.env_id), timeout=30).success, "initial Verify fails")

    stub.Step(pb.StepRequest(env_id=env.env_id, action=pb.Action(goto=pb.Goto(url=f"/orders/{ORDER}"))), timeout=30)
    obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
    check(milestones(obs)["open_order"], "milestone open_order reached after Step goto")

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(env.cdp_url)
        page = browser.contexts[0].pages[0]
        check(page.url.endswith(f"/orders/{ORDER}"), "direct CDP connection sees the same page")
        page.get_by_role("button", name="Ship").click()
        page.locator("#confirm-modal").get_by_role("button", name="Confirm").click()
        page.get_by_role("status").wait_for()

    stub.Step(pb.StepRequest(env_id=env.env_id, action=pb.Action(wait=pb.Wait(ms=100))), timeout=30)
    v = stub.Verify(pb.VerifyRequest(env_id=env.env_id), timeout=30)
    for c in v.checks:
        if not c.passed:
            print(f"    check {c.index} ({c.type}) failed: {c.detail}")
    check(v.success and all(c.passed for c in v.checks), f"Verify succeeded after shipping ({len(v.checks)} checks)")

    hb = stub.Heartbeat(pb.HeartbeatRequest(env_id=env.env_id), timeout=10)
    check(hb.lease_expires_at.seconds > time.time(), "Heartbeat renewed lease")
    stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)
    try:
        stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=10)
        check(False, "env invalidated after Release")
    except grpc.RpcError as e:
        check(e.code() == grpc.StatusCode.NOT_FOUND, "env invalidated after Release")

    try:
        stub.Step(pb.StepRequest(env_id="nope", action=pb.Action(wait=pb.Wait(ms=1))), timeout=10)
    except grpc.RpcError as e:
        check(e.code() == grpc.StatusCode.NOT_FOUND, "unknown env returns NOT_FOUND")
    print(f"Smoke test passed, total time {time.monotonic() - t0:.2f}s")


if __name__ == "__main__":
    main()
