"""benchmark runner：任务集 × 配置 × 重复次数，每个配置写一份轨迹，最后生成 markdown 报告。

用法（envd 需已启动）：
  uv run python scripts/run_bench.py --configs fast vision rule --repeats 1 --out runs/bench-m2

Verifier 阈值路由（Verifier 服务需已启动，见 reflexarc/verifier/server.py），每个 τ 单独跑一份：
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
FIRST = {"fast": "快执行器", "rule": "按规则选"}
CONFIG_NAMES = {
    "fast": "全程快执行器",
    "vision": "全程视觉",
    "rule": "规则路由",
    "teacher": "teacher",
    "verifier": "Verifier 阈值路由",
}


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", nargs="+", default=["fast", "vision", "rule"], choices=list(CONFIG_NAMES))
    ap.add_argument("--tasks", nargs="*", default=[], help="任务 id 前缀，默认全部")
    ap.add_argument("--split", choices=SPLITS, help="只跑划分清单（apps/splits.yaml）里这个集合的任务")
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--vision-role", default="vision", help="视觉执行器使用的模型角色（configs/models.yaml）")
    ap.add_argument(
        "--planner-role",
        default="teacher",
        help="teacher 配置用的 Planner 角色；评测自训 Planner 时用 planner（本机 vLLM）",
    )
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--out", default=f"runs/bench-{dt.datetime.now():%Y%m%d-%H%M}")
    ap.add_argument("--envd", default="127.0.0.1:50051")
    ap.add_argument("--fast", default="jev", choices=["jev", "dom"], help="快执行器；dom 已废弃，只在 Jev 不可用时兜底")
    ap.add_argument("--metrics-port", type=int, default=9465, help="Prometheus 指标端口，0 表示不开")
    ap.add_argument("--report-only", action="store_true", help="不重新运行，只根据已有轨迹生成报告")
    ap.add_argument("--resume", action="store_true", help="跳过输出目录里已有轨迹的任务 × seed，接着跑剩下的")
    ap.add_argument("--verifier-url", default="http://127.0.0.1:8601")
    ap.add_argument("--taus", nargs="+", type=float, default=[0.5], help="Verifier 阈值路由的 τ，每个值单独跑一份")
    ap.add_argument(
        "--verifier-first",
        choices=["fast", "rule"],
        default="fast",
        help="阈值路由的第一次派发：fast 一律先派快执行器（架构文档的定义），rule 按页面特征选，与规则路由相同",
    )
    ap.add_argument("--verifier-veto", action="store_true", help="Verifier 只能否决执行器的自报完成，不能升级超步数")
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
    # (输出子目录, 报告里的名字, τ)；verifier 按每个 τ 展开
    runs = [
        (
            f"verifier-{args.verifier_first}{'-veto' if args.verifier_veto else ''}-{t:g}",
            f"{CONFIG_NAMES[c]}（先{FIRST[args.verifier_first]}{'，只否决' if args.verifier_veto else ''}）τ={t:g}",
            t,
        )
        if c == "verifier"
        else (c, CONFIG_NAMES[c], None)
        for c in args.configs
        for t in (args.taus if c == "verifier" else [None])
    ]

    if not args.report_only:
        gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
        # Planner 只看到一个快执行器和视觉执行器
        fast = JevExecutor(gw) if args.fast == "jev" else DomExecutor(gw)
        executors = {args.fast: fast, "vision": VisionExecutor(gw, role=args.vision_role)}
        verifier = None
        if "verifier" in args.configs:
            verifier = HttpVerifier(args.verifier_url)
            print(f"Verifier 服务：{verifier.health()}", flush=True)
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
                    print(f"{label}：已有 {len(jobs) - len(todo)} 条，续跑 {len(todo)} 条", flush=True)
                eps = await run_batch(loop, todo, args.concurrency)
                ok = sum(e.success for e in eps)
                print(f"{label}：{ok}/{len(eps)}，累计花费 ${gw.budget.spent:.4f}", flush=True)

    summaries = [
        summarize(label, [e for e in read_episodes(out / sub) if e.task_id in tasks], tasks) for sub, label, _ in runs
    ]
    meta = {
        "生成时间": f"{dt.datetime.now():%Y-%m-%d %H:%M}",
        "任务集": f"{len(tasks)} 个任务{f'（{args.split}）' if args.split else ''} × {args.repeats} 次",
        "并发": str(args.concurrency),
        "执行器": f"快执行器 = {args.fast}，视觉 = vision（{args.vision_role} 角色），模型见 configs/models.yaml",
    }
    report = render_markdown("M2 基线报告", summaries, meta)
    (out / "report.md").write_text(report)
    print(report)


if __name__ == "__main__":
    asyncio.run(main())
