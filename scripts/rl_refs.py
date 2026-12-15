"""RL-04: fit executor latency profiles and per-task T_ref / C_ref from existing trajectories,
write the reference file read by GRPO training, and score each baseline's trajectories with
those references to verify the reward distribution.

  uv run python scripts/rl_refs.py --vision runs/bench-jev/vision \
      --runs runs/bench-jev/fast runs/bench-jev/rule runs/bench-jev/vision runs/ver01-jev/teacher runs/ver01-jev/rule \
      --out configs/reward_refs.json

Per-turn Planner latency uses --planner-turn-s (default 1s) and will be updated once the
self-trained Planner's latency is measured in RL-01.
"""

import argparse
import statistics
from pathlib import Path

from reflexarc.data.writer import read_episodes
from reflexarc.rl.reward import LatencyModel, References, RewardConfig, cost_of, reward, save_refs


def quantile(xs: list[float], q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * len(xs)))]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vision", required=True, help="vision-only baseline trajectory directory for T_ref and C_ref")
    ap.add_argument(
        "--runs",
        nargs="+",
        required=True,
        help="trajectory directories for fitting latency profiles and checking rewards",
    )
    ap.add_argument("--planner-turn-s", type=float, default=1.0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    runs = {r: list(read_episodes(Path(r))) for r in args.runs}
    episodes = [e for eps in runs.values() for e in eps]
    latency = LatencyModel.fit(episodes, args.planner_turn_s)
    cfg = RewardConfig()
    refs = References.fit(list(read_episodes(Path(args.vision))), latency, cfg)
    meta = {"vision_baseline": args.vision, "runs": args.runs, "planner_turn_s_measured": False}
    save_refs(Path(args.out), latency, refs, meta)

    print("## Executor Per-Step Latency (s)\n\n| Executor | Steps | P50 | P90 |\n|---|---|---|---|")
    per: dict[str, list[float]] = {}
    for e in episodes:
        for t in e.turns:
            c = t.exec_call
            if c and c.steps:
                per.setdefault(c.executor, []).extend([c.latency_s / len(c.steps)] * len(c.steps))
    for k, v in sorted(per.items()):
        print(f"| {k} | {len(v)} | {statistics.median(v):.2f} | {quantile(v, 0.9):.2f} |")

    print(f"\nT_ref, C_ref: {len(refs.t_ref)} tasks, median T_ref {statistics.median(refs.t_ref.values()):.1f}s,")
    print(f"median C_ref ${statistics.median(refs.c_ref.values()):.5f}\n")
    print("## Rewards by Trajectory Directory\n")
    print(
        "| Directory | Episodes | Succeeded | Success Reward P10 / P50 "
        "| Failure Reward P50 / Max | T/T_ref P50 | C/C_ref P50 |"
    )
    print("|---|---|---|---|---|---|---|")
    for r, eps in runs.items():
        scored = [(e, reward(e, cfg, latency, refs)) for e in eps]
        scored = [(e, x) for e, x in scored if x is not None and e.task_id in refs.t_ref]
        ok = [x for e, x in scored if e.success]
        bad = [x for e, x in scored if not e.success]
        t_ratio = [latency.estimate(e) / refs.t_ref[e.task_id] for e, _ in scored]
        c_ratio = [cost_of(e, cfg) / refs.c_ref[e.task_id] for e, _ in scored if refs.c_ref[e.task_id] > 0]
        print(
            f"| {r} | {len(scored)} | {len(ok)} | "
            f"{quantile(ok, 0.1):.3f} / {statistics.median(ok):.3f} | "
            f"{statistics.median(bad):.3f} / {max(bad):.3f} | "
            f"{statistics.median(t_ratio):.2f} | {statistics.median(c_ratio):.2f} |"
        )


if __name__ == "__main__":
    main()
