"""ENV-08 acceptance: reproducibility and concurrency soak test.

  repro: Reset the same (task, seed) N times; compare the Observe accessibility tree hash
         and the Verify result after running the same golden solution script.
  soak : Run golden solutions for all tasks in a loop with W concurrent workers for D minutes;
         sample envd memory, Chromium process count, instance container count, and work_dir
         leftovers every minute, check for leaks on exit, and report Reset latency distribution.

Usage (start envd with configs/envd.soak.yaml):
  uv run python scripts/envd_soak.py repro --runs 100
  uv run python scripts/envd_soak.py soak --workers 8 --minutes 60 --out /tmp/soak.json
"""

import argparse
import hashlib
import importlib.util
import json
import os
import random
import re
import statistics
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

import grpc
from playwright.sync_api import sync_playwright

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

ROOT = Path(__file__).resolve().parents[1]
ADDR = "127.0.0.1:50051"
METRICS = "http://127.0.0.1:9464/metrics"
WORK_DIR = Path("/tmp/reflexarc-envd-soak")


def load_golden() -> dict:
    path = ROOT / "apps" / "shop-admin" / "tasks" / "golden.py"
    spec = importlib.util.spec_from_file_location("golden_shop_admin", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.GOLDEN


def quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, int(q * (len(s) - 1) + 0.5))]


def run_one(stub, pw, golden, task_id: str, seed: int) -> dict:
    t0 = time.monotonic()
    env = stub.Reset(pb.ResetRequest(task_id=task_id, seed=seed), timeout=180)
    reset_s = time.monotonic() - t0
    try:
        obs = stub.Observe(pb.ObserveRequest(env_id=env.env_id), timeout=30)
        ax_hash = hashlib.sha256((obs.url.split("/", 3)[-1] + "\n" + obs.ax_tree).encode()).hexdigest()[:16]
        browser = pw.chromium.connect_over_cdp(env.cdp_url)
        try:
            page = browser.contexts[0].pages[0]
            page.set_default_timeout(15_000)
            parts = page.url.split("/", 3)
            answer = golden[task_id](page, f"{parts[0]}//{parts[2]}") or ""
        finally:
            browser.close()
        v = stub.Verify(pb.VerifyRequest(env_id=env.env_id, answer=answer), timeout=30)
        return {
            "task": task_id,
            "reset_s": reset_s,
            "ax_hash": ax_hash,
            "success": v.success,
            "total_s": time.monotonic() - t0,
        }
    finally:
        stub.Release(pb.ReleaseRequest(env_id=env.env_id), timeout=10)


def repro(args) -> None:
    stub = env_pb2_grpc.EnvServiceStub(grpc.insecure_channel(ADDR))
    golden = load_golden()
    tasks = args.tasks or [
        "shop.order.ship_oldest_003",
        "shop.refund.distractor_012",
        "shop.product.offline_zero_stock_022",
    ]
    ok = True
    with sync_playwright() as pw:
        for task_id in tasks:
            hashes, results = set(), []
            for i in range(args.runs):
                r = run_one(stub, pw, golden, task_id, seed=args.seed)
                hashes.add(r["ax_hash"])
                results.append(r["success"])
                if (i + 1) % 25 == 0:
                    print(f"  {task_id}: {i + 1}/{args.runs}", flush=True)
            consistent = len(hashes) == 1 and all(results)
            ok &= consistent
            print(
                f"{'✓' if consistent else '✗'} {task_id}: {args.runs} resets, {len(hashes)} unique ax_tree hashes, "
                f"Verify passed {sum(results)}/{args.runs}",
                flush=True,
            )
    raise SystemExit(0 if ok else 1)


def scrape(name: str) -> float:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    text = opener.open(METRICS, timeout=5).read().decode()
    total = 0.0
    for line in text.splitlines():
        if re.match(rf"^{name}(\{{.*\}})? ", line):
            total += float(line.rsplit(" ", 1)[1])
    return total


def sample() -> dict:
    ps = subprocess.run(["ps", "-axo", "pid,rss,command"], capture_output=True, text=True).stdout.splitlines()
    envd_rss = sum(int(line.split()[1]) for line in ps if re.search(r"bin/envd\S* -config", line))
    chrome = sum(1 for line in ps if str(WORK_DIR) in line and "--type=" not in line)
    containers = subprocess.run(
        ["docker", "ps", "-q", "--filter", "name=reflexarc-env-"], capture_output=True, text=True
    ).stdout.split()
    leftovers = len(list(WORK_DIR.iterdir())) if WORK_DIR.exists() else 0
    return {
        "t": time.time(),
        "load1": os.getloadavg()[0],
        "mem_avail_gb": mem_available_gb(),
        "envd_rss_mb": envd_rss / 1024,
        "chrome_browsers": chrome,
        "containers": len(containers),
        "work_dirs": leftovers,
        "goroutines": scrape("go_goroutines"),
        "instances": scrape("envd_pool_instances"),
        "quarantined": scrape("envd_pool_quarantined_total"),
        "expired": scrape("envd_pool_leases_expired_total"),
    }


def mem_available_gb() -> float | None:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None
    m = re.search(r"^MemAvailable:\s+(\d+) kB", meminfo.read_text(), re.M)
    return int(m.group(1)) / 1024 / 1024 if m else None


def soak(args) -> None:
    golden = load_golden()
    ids = sorted(golden)
    deadline = time.monotonic() + args.minutes * 60
    results: list[dict] = []
    errors: list[str] = []
    lock = threading.Lock()

    def worker(n: int) -> None:
        stub = env_pb2_grpc.EnvServiceStub(grpc.insecure_channel(ADDR))
        rng = random.Random(n)
        with sync_playwright() as pw:
            while time.monotonic() < deadline:
                task_id = rng.choice(ids)
                try:
                    r = run_one(stub, pw, golden, task_id, seed=rng.randint(0, 1000))
                    with lock:
                        results.append(r)
                except Exception as e:  # noqa: BLE001 record error and continue soak test
                    with lock:
                        errors.append(f"{task_id}: {type(e).__name__}: {str(e).splitlines()[0][:200]}")

    samples = [sample()]
    threads = [threading.Thread(target=worker, args=(i,), daemon=True) for i in range(args.workers)]
    for t in threads:
        t.start()
    while any(t.is_alive() for t in threads):
        time.sleep(min(60, max(1, deadline - time.monotonic())))
        s = sample()
        samples.append(s)
        with lock:
            done, failed = len(results), sum(not r["success"] for r in results)
        print(
            f"[{(s['t'] - samples[0]['t']) / 60:5.1f} min] completed {done} "
            f"(Verify failed {failed}, errors {len(errors)})"
            f" envd {s['envd_rss_mb']:.0f}MB goroutines {s['goroutines']:.0f} browsers {s['chrome_browsers']}"
            f" containers {s['containers']} instances {s['instances']:.0f} load {s['load1']:.1f}",
            flush=True,
        )
    for t in threads:
        t.join()
    time.sleep(5)
    samples.append(sample())

    cold = [r["reset_s"] for r in results[: args.workers]]
    warm = [r["reset_s"] for r in results[args.workers :]] or cold
    after_warmup = [s for s in samples if s["t"] - samples[0]["t"] > 120] or samples
    report = {
        "workers": args.workers,
        "minutes": args.minutes,
        "episodes": len(results),
        "verify_failed": sum(not r["success"] for r in results),
        "errors": errors[:50],
        "error_count": len(errors),
        "reset_s": {
            "cold_p50": statistics.median(cold) if cold else None,
            "warm_p50": quantile(warm, 0.5),
            "warm_p95": quantile(warm, 0.95),
            "warm_p99": quantile(warm, 0.99),
        },
        "episode_s_p50": quantile([r["total_s"] for r in results], 0.5),
        "max_load1": max(s["load1"] for s in samples),
        "min_mem_avail_gb": min((s["mem_avail_gb"] for s in samples if s["mem_avail_gb"] is not None), default=None),
        "leak_check": {
            "max_chrome_browsers": max(s["chrome_browsers"] for s in samples),
            "max_containers": max(s["containers"] for s in samples),
            "max_work_dirs": max(s["work_dirs"] for s in samples),
            "envd_rss_mb_first": after_warmup[0]["envd_rss_mb"],
            "envd_rss_mb_last": samples[-1]["envd_rss_mb"],
            "goroutines_first": after_warmup[0]["goroutines"],
            "goroutines_last": samples[-1]["goroutines"],
            "quarantined": samples[-1]["quarantined"],
            "expired": samples[-1]["expired"],
        },
        "samples": samples,
    }
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print(json.dumps({k: v for k, v in report.items() if k != "samples"}, ensure_ascii=False, indent=2))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("repro")
    r.add_argument("--runs", type=int, default=100)
    r.add_argument("--seed", type=int, default=42)
    r.add_argument("--tasks", nargs="*")
    s = sub.add_parser("soak")
    s.add_argument("--workers", type=int, default=8)
    s.add_argument("--minutes", type=float, default=60)
    s.add_argument("--out", default="soak.json")
    args = ap.parse_args()
    repro(args) if args.cmd == "repro" else soak(args)


if __name__ == "__main__":
    main()
