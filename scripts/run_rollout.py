"""Batch trajectory rollout: tasks x seeds executed concurrently under a policy (rule / fast / vision / teacher).

Usage (envd must be running):
  uv run python scripts/run_rollout.py --policy rule --concurrency 8 --out runs/rule
  uv run python scripts/run_rollout.py --policy teacher --tasks shop.order --seeds 0 1
"""

import argparse
import asyncio
import statistics
import time
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data.tasks import load_tasks
from reflexarc.data.writer import TrajectoryWriter
from reflexarc.executors.dom import DomExecutor
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.executors.jev import JevExecutor
from reflexarc.executors.vision import VisionExecutor
from reflexarc.obs import setup_logging, start_metrics
from reflexarc.rollout.env_client import EnvClient
from reflexarc.rollout.loop import AgentLoop, episode_cost
from reflexarc.rollout.policy import RuleRouter, TeacherPolicy
from reflexarc.rollout.runner import run_batch

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--policy", default="rule", choices=["rule", "fast", "vision", "teacher"])
    ap.add_argument("--tasks", nargs="*", default=[], help="task ID prefixes (default: all)")
    ap.add_argument("--seeds", nargs="*", type=int, default=[0])
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--out", default="runs/latest")
    ap.add_argument("--envd", default="127.0.0.1:50051")
    ap.add_argument(
        "--fast",
        default="jev",
        choices=["jev", "dom"],
        help="fast executor; dom is deprecated and kept as a fallback when Jev is unavailable",
    )
    ap.add_argument("--metrics-port", type=int, default=9465, help="Prometheus metrics port (0 to disable)")
    args = ap.parse_args()

    setup_logging()
    start_metrics(args.metrics_port)
    load_dotenv(ROOT / ".env")
    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    fast = JevExecutor(gw) if args.fast == "jev" else DomExecutor(gw)
    executors = {args.fast: fast, "vision": VisionExecutor(gw)}
    policy = TeacherPolicy(gw) if args.policy == "teacher" else RuleRouter(args.policy, fast=args.fast)
    tasks = [t for t in load_tasks().values() if not args.tasks or any(t.id.startswith(p) for p in args.tasks)]
    jobs = [(t, s) for s in args.seeds for t in sorted(tasks, key=lambda t: t.id)]
    writer = TrajectoryWriter(Path(args.out))

    def report(ep) -> None:
        execs = [t.exec_call.executor for t in ep.turns if t.exec_call]
        fail = f" {ep.failure.category}: {ep.failure.reason[:60]}" if ep.failure and not ep.success else ""
        print(
            f"{'✓' if ep.success else '✗'} {ep.task_id} seed{ep.seed} {ep.reward['wall_s']:.1f}s "
            f"${episode_cost(ep).api_usd:.4f} {'→'.join(execs)}{fail}",
            flush=True,
        )

    t0 = time.monotonic()
    async with EnvClient(args.envd) as client:
        loop = AgentLoop(client, policy, executors, gw, writer)
        episodes = await run_batch(loop, jobs, args.concurrency, on_done=report)

    ok = sum(e.success for e in episodes)
    walls = sorted(e.reward["wall_s"] for e in episodes)
    p90 = walls[int(0.9 * (len(walls) - 1))]
    vision_calls = sum(t.exec_call.executor == "vision" for e in episodes for t in e.turns if t.exec_call)
    all_calls = sum(1 for e in episodes for t in e.turns if t.exec_call)
    print(
        f"\n{policy.name}: succeeded {ok}/{len(episodes)} ({ok / len(episodes):.0%}), "
        f"wall median {statistics.median(walls):.1f}s / P90 {p90:.1f}s, "
        f"total cost ${gw.budget.spent:.4f}, vision share {vision_calls}/{all_calls}, "
        f"total time {time.monotonic() - t0:.0f}s"
    )
    print(f"Trajectories written to {args.out}")


if __name__ == "__main__":
    asyncio.run(main())
