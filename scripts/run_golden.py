"""通过 envd 跑所有任务的标准答案脚本：

1. Reset 后什么都不做，Verify 必须失败；
2. 用 Playwright 经 cdp_url 执行标准答案脚本，Verify 必须成功。

用法：先 make envd-run，再 make golden（或 uv run python scripts/run_golden.py [任务 id 前缀...]）。
"""

import importlib.util
import sys
import time
from pathlib import Path

import grpc
from playwright.sync_api import sync_playwright

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

ROOT = Path(__file__).resolve().parents[1]
ADDR = "127.0.0.1:50051"


def load_golden() -> dict:
    """合并所有应用（apps/*/tasks/golden.py）的标准答案脚本。"""
    out: dict = {}
    for path in sorted(ROOT.glob("apps/*/tasks/golden.py")):
        app = path.parent.parent.name.replace("-", "_")
        spec = importlib.util.spec_from_file_location(f"golden_{app}", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        out.update(module.GOLDEN)
    return out


def failed_checks(v: pb.VerifyResponse) -> str:
    return "; ".join(f"#{c.index} {c.type}: {c.detail}" for c in v.checks if not c.passed)


def run_task(stub, pw, task_id: str, fn) -> tuple[bool, str]:
    env = stub.Reset(pb.ResetRequest(task_id=task_id, seed=1), timeout=180)
    try:
        before = stub.Verify(pb.VerifyRequest(env_id=env.env_id), timeout=30)
        if before.success:
            return False, "什么都不做时 Verify 就已成功"
        browser = pw.chromium.connect_over_cdp(env.cdp_url)
        try:
            page = browser.contexts[0].pages[0]
            page.set_default_timeout(10_000)
            base = page.url.split("/", 3)
            answer = fn(page, f"{base[0]}//{base[2]}") or ""
        finally:
            browser.close()
        after = stub.Verify(pb.VerifyRequest(env_id=env.env_id, answer=answer), timeout=30)
        if not after.success:
            return False, f"标准答案执行后 Verify 失败：{failed_checks(after)}"
        return True, f"答案：{answer}" if answer else ""
    finally:
        stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)


def main() -> None:
    prefixes = sys.argv[1:]
    golden = load_golden()
    ids = sorted(i for i in golden if not prefixes or any(i.startswith(p) for p in prefixes))
    stub = env_pb2_grpc.EnvServiceStub(grpc.insecure_channel(ADDR))
    passed = 0
    t0 = time.monotonic()
    with sync_playwright() as pw:
        for task_id in ids:
            start = time.monotonic()
            try:
                ok, info = run_task(stub, pw, task_id, golden[task_id])
            except Exception as e:  # noqa: BLE001 单个任务出错不影响其他任务
                ok, info = False, f"{type(e).__name__}: {str(e).splitlines()[0]}"
            passed += ok
            print(f"{'✓' if ok else '✗'} {task_id} {time.monotonic() - start:.1f}s {info}", flush=True)
    print(f"{passed}/{len(ids)} 通过，总耗时 {time.monotonic() - t0:.0f}s")
    sys.exit(0 if passed == len(ids) else 1)


if __name__ == "__main__":
    main()
