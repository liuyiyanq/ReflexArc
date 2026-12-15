"""Run golden solution scripts for all tasks via envd:

1. Immediately after Reset with no actions taken, Verify must fail;
2. After running the golden script via Playwright over cdp_url, Verify must pass.

Usage: run `make envd-run` first, then `make golden` (or `uv run python scripts/run_golden.py [task_id_prefix...]`).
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
    """Merge golden solution scripts from all apps (apps/*/tasks/golden.py)."""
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
            return False, "Verify already succeeded before taking any action"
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
            return False, f"Verify failed after golden script: {failed_checks(after)}"
        return True, f"answer: {answer}" if answer else ""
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
            except Exception as e:  # noqa: BLE001 isolate single-task errors from the rest
                ok, info = False, f"{type(e).__name__}: {str(e).splitlines()[0]}"
            passed += ok
            print(f"{'✓' if ok else '✗'} {task_id} {time.monotonic() - start:.1f}s {info}", flush=True)
    print(f"{passed}/{len(ids)} passed, total time {time.monotonic() - t0:.0f}s")
    sys.exit(0 if passed == len(ids) else 1)


if __name__ == "__main__":
    main()
