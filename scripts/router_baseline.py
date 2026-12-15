"""VER-05: train a lightweight routing model, output cross-fitted AUC and per-task scores,
then run it live as a routing policy.

uv run python scripts/router_baseline.py fit runs/bench-jev/fast --out runs/router
uv run python scripts/router_baseline.py run runs/router/scores.json --tau 0.5 --out runs/bench-router
uv run python scripts/router_baseline.py run runs/router/scores.json --split test --repeats 5 --out runs/eval02-score
# For evaluation: train on train/val only, score test/test_app only
uv run python scripts/router_baseline.py fit runs/bench-jev/fast --splits train val \
    --predict-splits test test_app --out runs/router-heldout
"""

import argparse
import asyncio
import json
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data.splits import SPLITS, Manifest
from reflexarc.data.tasks import load_tasks
from reflexarc.data.writer import TrajectoryWriter, read_episodes
from reflexarc.eval.benchmark import render_markdown, summarize
from reflexarc.eval.router_model import cross_fit, fit_predict, samples_from
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.executors.jev import JevExecutor
from reflexarc.executors.vision import VisionExecutor
from reflexarc.obs import setup_logging
from reflexarc.rollout.env_client import EnvClient
from reflexarc.rollout.loop import AgentLoop, LoopConfig
from reflexarc.rollout.policy import ScoredRouter
from reflexarc.rollout.runner import run_batch

ROOT = Path(__file__).resolve().parents[1]


def fit(args) -> None:
    tasks = load_tasks()
    split_of = Manifest.load().task_splits(tasks)
    episodes = [ep for r in args.runs for ep in read_episodes(Path(r))]
    samples = samples_from([ep for ep in episodes if split_of.get(ep.task_id) in args.splits], tasks)
    scores, auc = cross_fit(samples)
    if args.predict_splits:
        targets = samples_from([ep for ep in episodes if split_of.get(ep.task_id) in args.predict_splits], tasks)
        scores |= fit_predict(samples, targets)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    by_instruction = {tasks[t].instruction: p for t, p in scores.items()}
    (out / "scores.json").write_text(
        json.dumps({"auc": auc, "by_task": scores, "by_instruction": by_instruction}, ensure_ascii=False, indent=2)
    )
    pos = sum(s.label for s in samples)
    print(
        f"{len(samples)} samples (fast executor succeeded {pos}), {len(scores)} tasks, "
        f"5-fold group cross-fit AUC = {auc:.3f}"
    )


async def run(args) -> None:
    setup_logging()
    load_dotenv(ROOT / ".env")
    data = json.loads(Path(args.scores).read_text())
    tasks = load_tasks()
    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    executors = {"jev": JevExecutor(gw), "vision": VisionExecutor(gw)}
    policy = ScoredRouter(scores=data["by_instruction"], tau=args.tau)
    out = Path(args.out)
    split_of = Manifest.load().task_splits(tasks)
    keys = [k for k in sorted(tasks) if k in data["by_task"] and (args.split is None or split_of.get(k) == args.split)]
    jobs = [(tasks[k], seed) for seed in range(args.repeats) for k in keys]
    async with EnvClient("127.0.0.1:50051") as client:
        loop = AgentLoop(client, policy, executors, gw, TrajectoryWriter(out / "score"), cfg=LoopConfig(split="bench"))
        await run_batch(loop, jobs, args.concurrency)
    scope = f" ({args.split})" if args.split else ""
    s = summarize(f"Router model (tau={args.tau:g})", list(read_episodes(out / "score")), tasks)
    report = render_markdown(
        "Router Model Baseline",
        [s],
        {"Cross-fit AUC": f"{data['auc']:.3f}", "Task set": f"{len(keys)} tasks{scope} x {args.repeats} runs"},
    )
    (out / "report.md").write_text(report)
    print("\n## ".join(report.split("\n## ")[:2]))


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fit")
    f.add_argument("runs", nargs="+")
    f.add_argument("--out", required=True)
    f.add_argument(
        "--splits", nargs="+", choices=SPLITS, default=["train", "val", "test"], help="use tasks from these splits only"
    )
    f.add_argument(
        "--predict-splits",
        nargs="*",
        choices=SPLITS,
        default=[],
        help="score these splits without training, using the model fitted on --splits",
    )
    r = sub.add_parser("run")
    r.add_argument("scores")
    r.add_argument("--tau", type=float, default=0.5)
    r.add_argument("--split", choices=SPLITS, help="run only tasks in this split from the manifest")
    r.add_argument("--repeats", type=int, default=1)
    r.add_argument("--concurrency", type=int, default=8)
    r.add_argument("--out", required=True)
    args = ap.parse_args()
    fit(args) if args.cmd == "fit" else asyncio.run(run(args))


if __name__ == "__main__":
    main()
