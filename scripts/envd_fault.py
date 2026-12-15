"""envd fault injection: verify that when an app container dies or the browser crashes,
the bad instance is quarantined and replaced, and Reset still returns a healthy instance.

Usage: run `make envd-run` (min_idle=1) first, then `uv run python scripts/envd_fault.py`.
Requires docker access (DOCKER_HOST pointing to colima).
"""

import json
import re
import subprocess
import sys
import time
import urllib.request

import grpc
from playwright.sync_api import sync_playwright

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

ADDR = "127.0.0.1:50051"
METRICS = "http://127.0.0.1:9464/metrics"
TASK = "shop.order.ship_oldest_003"


def check(cond: bool, msg: str) -> None:
    print(("  ✓ " if cond else "  ✗ ") + msg)
    if not cond:
        sys.exit(1)


def metric(name: str) -> dict[str, float]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    text = opener.open(METRICS, timeout=5).read().decode()
    out = {}
    for line in text.splitlines():
        m = re.match(rf"^{name}\{{(.*)\}} (\S+)$", line)
        if m:
            out[m.group(1)] = float(m.group(2))
    return out


def metrics_up() -> bool:
    try:
        metric("envd_pool_instances")
        return True
    except OSError:
        return False


def instances(state: str) -> int:
    return int(sum(v for k, v in metric("envd_pool_instances").items() if f'state="{state}"' in k))


def quarantined() -> int:
    return int(sum(metric("envd_pool_quarantined_total").values()))


def wait_until(cond, timeout: float = 60) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.5)
    return False


def env_containers() -> list[str]:
    out = subprocess.run(
        ["docker", "ps", "--filter", "name=reflexarc-env-", "--format", "{{json .Names}}"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [json.loads(line) for line in out.splitlines()]


def main() -> None:
    stub = env_pb2_grpc.EnvServiceStub(grpc.insecure_channel(ADDR))
    check(wait_until(metrics_up), "envd is running")
    check(wait_until(lambda: instances("idle") >= 1), "idle instance available")
    base = quarantined()

    print("Scenario 1: idle instance's app container is killed")
    for name in env_containers():
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, check=True)
    t0 = time.monotonic()
    env = stub.Reset(pb.ResetRequest(task_id=TASK, seed=1), timeout=180)
    check(
        bool(env.env_id),
        f"Reset succeeded after replacing instance ({time.monotonic() - t0:.1f}s, env_id={env.env_id})",
    )
    check(quarantined() > base, f"bad instance quarantined (total quarantined: {quarantined()})")
    obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
    check(obs.url.endswith("/orders"), "new instance is observable")
    stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)

    print("Scenario 2: leased browser crashes")
    base = quarantined()
    env = stub.Reset(pb.ResetRequest(task_id=TASK, seed=2), timeout=180)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(env.cdp_url)
        cdp = browser.new_browser_cdp_session()
        try:
            cdp.send("Browser.crash")
        except Exception:  # noqa: BLE001 connection drops immediately when browser crashes
            pass
    time.sleep(1)
    try:
        stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
        check(False, "Observe returns error after browser crash")
    except grpc.RpcError as e:
        check(e.code() == grpc.StatusCode.INTERNAL, f"Observe returns error after browser crash ({e.code().name})")
    stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)
    check(wait_until(lambda: quarantined() > base), "crashed instance quarantined after release")
    check(wait_until(lambda: instances("idle") >= 1), "replacement instance ready")
    env = stub.Reset(pb.ResetRequest(task_id=TASK, seed=3), timeout=180)
    check(bool(env.env_id), f"subsequent Reset succeeded (env_id={env.env_id})")
    stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)
    print("Fault injection passed")


if __name__ == "__main__":
    main()
