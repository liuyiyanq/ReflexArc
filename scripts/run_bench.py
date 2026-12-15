"""Benchmark runner: task set x configs x repeats; writes trajectories per config and renders a Markdown report.

Usage (envd must be running):
  uv run python scripts/run_bench.py --configs fast vision rule --repeats 1 --out runs/bench-m2

Verifier threshold routing (Verifier service must be running, see reflexarc/verifier/server.py), one run per tau:
  uv run python scripts/run_bench.py --configs verifier --taus 0.3 0.5 0.7 --split val --out runs/ver04-val
"""

import argparse
import asyncio
import datetime as dt
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data.splits import SPLITS, Manifest
from reflexarc.data.tasks import load_tasks
from reflexarc.data.writer import EPISODES_FILE, TrajectoryWriter, read_episodes
from reflexarc.eval.benchmark import render_markdown, summarize
from reflexarc.executors.dom import DomExecutor
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.executors.jev import JevExecutor
from reflexarc.executors.vision import VisionExecutor
from reflexarc.obs import setup_logging, start_metrics
from reflexarc.rollout.env_client import EnvClient
from reflexarc.rollout.loop import AgentLoop, LoopConfig
from reflexarc.rollout.policy import RuleRouter, TeacherPolicy, VerifierRouter
from reflexarc.rollout.runner import run_batch
from reflexarc.verifier.client import HttpVerifier

ROOT = Path(__file__).resolve().parents[1]
FIRST = {"fast": "fast executor", "rule": "rule-selected"}
CONFIG_NAMES = {
    "fast": "Fast-only",
    "vision": "Vision-only",
    "rule": "Rule routing",
    "teacher": "teacher",
    "verifier": "Verifier threshold routing",
}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", nargs="+", default=["fast", "vision", "rule"], choices=list(CONFIG_NAMES))
    ap.add_argument("--tasks", nargs="*", default=[], help="task ID prefixes (default: all)")
    ap.add_argument("--split", choices=SPLITS, help="run only tasks in this split from apps/splits.yaml")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--vision-role", default="vision", help="model role for the vision executor (configs/models.yaml)")
    ap.add_argument(
        "--planner-role",
        default="teacher",
        help="Planner role for the teacher config; use planner (local vLLM) when evaluating a self-trained Planner",
    )
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--out", default=f"runs/bench-{dt.datetime.now():%Y%m%d-%H%M}")
    ap.add_argument("--envd", default="127.0.0.1:50051")
    ap.add_argument(
        "--fast",
        default="jev",
        choices=["jev", "dom"],
        help="fast executor; dom is deprecated and kept as a fallback when Jev is unavailable",
    )
    ap.add_argument("--metrics-port", type=int, default=9465, help="Prometheus metrics port (0 to disable)")
    ap.add_argument("--report-only", action="store_true", help="skip rollout and generate report from existing runs")
    ap.add_argument(
        "--resume", action="store_true", help="skip (task, seed) pairs already in the output dir and run the rest"
    )
    ap.add_argument("--verifier-url", default="http://127.0.0.1:8601")
    ap.add_argument("--taus", nargs="+", type=float, default=[0.5], help="tau values for Verifier threshold routing")
    ap.add_argument(
        "--verifier-first",
        choices=["fast", "rule"],
        default="fast",
        help="first dispatch for threshold routing: fast always starts with the fast executor; "
        "rule picks by page features (same as rule routing)",
    )
    ap.add_argument(
        "--verifier-veto",
        action="store_true",
        help="allow Verifier only to veto claimed_done, not escalate on step-limit exhaustion",
    )
    args = ap.parse_args()

    setup_logging()
    start_metrics(args.metrics_port)
    load_dotenv(ROOT / ".env")
    out = Path(args.out)
    tasks = {k: t for k, t in load_tasks().items() if not args.tasks or any(k.startswith(p) for p in args.tasks)}
    if args.split:
        split_of = Manifest.load().task_splits(tasks)
        tasks = {k: t for k, t in tasks.items() if split_of.get(k) == args.split}
    jobs = [(tasks[k], seed) for seed in range(args.repeats) for k in sorted(tasks)]
    # (output subdir, report label, tau); verifier expands across each tau
    runs = [
        (
            f"verifier-{args.verifier_first}{'-veto' if args.verifier_veto else ''}-{t:g}",
            f"{CONFIG_NAMES[c]} (first={FIRST[args.verifier_first]}"
            f"{', veto-only' if args.verifier_veto else ''}) tau={t:g}",
            t,
        )
        if c == "verifier"
        else (c, CONFIG_NAMES[c], None)
        for c in args.configs
        for t in (args.taus if c == "verifier" else [None])
    ]

    if not args.report_only:
        gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
        # Planner sees only one fast executor and the vision executor
        fast = JevExecutor(gw) if args.fast == "jev" else DomExecutor(gw)
        executors = {args.fast: fast, "vision": VisionExecutor(gw, role=args.vision_role)}
        verifier = None
        if "verifier" in args.configs:
            verifier = HttpVerifier(args.verifier_url)
            print(f"Verifier service: {verifier.health()}", flush=True)
        async with EnvClient(args.envd) as client:
            for sub, label, tau in runs:
                if tau is not None:
                    policy = VerifierRouter(mode=args.verifier_first, fast=args.fast, tau=tau, veto=args.verifier_veto)
                elif sub == "teacher":
                    policy = TeacherPolicy(gw, role=args.planner_role, name=args.planner_role)
                else:
                    policy = RuleRouter(sub, fast=args.fast)
                loop = AgentLoop(
                    client,
                    policy,
                    executors,
                    gw,
                    TrajectoryWriter(out / sub),
                    verifier=verifier if tau is not None else None,
                    cfg=LoopConfig(split="bench"),
                )
                todo = jobs
                if args.resume and (out / sub / EPISODES_FILE).exists():
                    done = {(e.task_id, e.seed) for e in read_episodes(out / sub)}
                    todo = [(t, s) for t, s in jobs if (t.id, s) not in done]
                    print(f"{label}: {len(jobs) - len(todo)} done, resuming {len(todo)}", flush=True)
                eps = await run_batch(loop, todo, args.concurrency)
                ok = sum(e.success for e in eps)
                print(f"{label}: {ok}/{len(eps)}, cumulative cost ${gw.budget.spent:.4f}", flush=True)

    summaries = [
        summarize(label, [e for e in read_episodes(out / sub) if e.task_id in tasks], tasks) for sub, label, _ in runs
    ]
    meta = {
        "Generated at": f"{dt.datetime.now():%Y-%m-%d %H:%M}",
        "Task set": f"{len(tasks)} tasks{f' ({args.split})' if args.split else ''} x {args.repeats} runs",
        "Concurrency": str(args.concurrency),
        "Executors": f"fast = {args.fast}, vision = vision (role {args.vision_role}); see configs/models.yaml",
    }
    report = render_markdown("M2 Baseline Report", summaries, meta)
    (out / "report.md").write_text(report)
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
