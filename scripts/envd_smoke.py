"""envd 冒烟：用 Python stub 跑通 Reset → Observe → Step → Verify → Release。

中途用 Playwright 通过 cdp_url 直连沙箱浏览器点击按钮，模拟 DOM 类执行器的路径。
用法：先 make envd-run，再 make envd-smoke。
"""

import sys
import time

import grpc
from playwright.sync_api import sync_playwright

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

ADDR = "127.0.0.1:50051"
TASK = "shop.smoke.ship_001"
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
    check(env.cdp_url.startswith("ws://127.0.0.1:"), "返回 cdp_url")

    obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
    print(f"Observe url={obs.url} title={obs.title}")
    check(obs.url.endswith("/orders"), "起始页是订单列表")
    check(obs.screenshot_width == 768 and obs.screenshot[:4] == b"\x89PNG", "截图 768 宽 PNG")
    check(obs.features.interactive_count > 0, f"可交互元素 {obs.features.interactive_count} 个")
    check('heading "订单管理"' in obs.ax_tree, "无障碍树里有页面标题")
    check(milestones(obs) == {"open_order": False}, "里程碑尚未达成")
    check(not stub.Verify(pb.VerifyRequest(env_id=env.env_id), timeout=30).success, "初始状态 Verify 失败")

    stub.Step(pb.StepRequest(env_id=env.env_id, action=pb.Action(goto=pb.Goto(url=f"/orders/{ORDER}"))), timeout=30)
    obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
    check(milestones(obs) == {"open_order": True}, "Step goto 后里程碑 open_order 达成")

    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(env.cdp_url)
        page = browser.contexts[0].pages[0]
        check(page.url.endswith(f"/orders/{ORDER}"), "CDP 直连看到的是同一个页面")
        page.get_by_role("button", name="发货").click()
        page.locator("#confirm-modal").get_by_role("button", name="确定").click()
        page.get_by_role("status").wait_for()

    stub.Step(pb.StepRequest(env_id=env.env_id, action=pb.Action(wait=pb.Wait(ms=100))), timeout=30)
    v = stub.Verify(pb.VerifyRequest(env_id=env.env_id), timeout=30)
    for c in v.checks:
        if not c.passed:
            print(f"    检查 {c.index}（{c.type}）未通过：{c.detail}")
    check(v.success and all(c.passed for c in v.checks), f"发货后 Verify 成功（{len(v.checks)} 项检查）")

    hb = stub.Heartbeat(pb.HeartbeatRequest(env_id=env.env_id), timeout=10)
    check(hb.lease_expires_at.seconds > time.time(), "Heartbeat 续租")
    stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)
    try:
        stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=10)
        check(False, "Release 后 env 失效")
    except grpc.RpcError as e:
        check(e.code() == grpc.StatusCode.NOT_FOUND, "Release 后 env 失效")

    try:
        stub.Step(pb.StepRequest(env_id="nope", action=pb.Action(wait=pb.Wait(ms=1))), timeout=10)
    except grpc.RpcError as e:
        check(e.code() == grpc.StatusCode.NOT_FOUND, "未知 env 返回 NOT_FOUND")
    print(f"冒烟通过，总耗时 {time.monotonic() - t0:.2f}s")


if __name__ == "__main__":
    main()
