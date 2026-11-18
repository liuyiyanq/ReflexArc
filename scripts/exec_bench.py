"""执行器评测：在 shop-admin 的 10 个单步子目标上运行执行器，用 envd 的 Verify 判定成功。

一个“单步子目标”就是一次 dispatch 能完成的任务：子目标文字直接用任务指令。
输出成功率、执行器自报完成率、单次子目标的花费和耗时、每次模型调用的平均输入 token。

用法（envd 需已启动）：
  uv run python scripts/exec_bench.py --runs 3
  uv run python scripts/exec_bench.py --executor dom --role dom --runs 3   # 已废弃的 dom 执行器，只做对照
"""

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import yaml
from dotenv import load_dotenv

from reflexarc.executors.base import ExecRequest
from reflexarc.executors.dom import DomExecutor
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.executors.jev import JevExecutor
from reflexarc.rollout.env_client import EnvClient

ROOT = Path(__file__).resolve().parents[1]
SUBGOAL_TASKS = [
    "shop.order.ship_by_no_001",
    "shop.order.ship_by_customer_002",
    "shop.order.cancel_004",
    "shop.order.note_add_006",
    "shop.order.note_delete_007",
    "shop.refund.create_basic_010",
    "shop.refund.approve_013",
    "shop.product.price_020",
    "shop.product.online_023",
    "shop.settings.notify_026",
]


def load_instructions() -> dict[str, str]:
    out = {}
    for f in (ROOT / "apps" / "shop-admin" / "tasks").glob("*.yaml"):
        for t in yaml.safe_load(f.read_text()):
            out[t["id"]] = t["instruction"]
    return out


async def run_one(client, gw, executor, task_id: str, subgoal: str, max_steps: int, seed: int) -> dict:
    async with client.env(task_id, seed=seed) as env:
        result = await gw.run(executor, ExecRequest(subgoal=subgoal, max_steps=max_steps, deadline_s=180), env)
        v = await env.verify(answer=result.message)
    calls = max(1, len(result.steps) + (result.status == "claimed_done"))
    return {
        "task": task_id,
        "success": v.success,
        "status": result.status,
        "error_code": result.error_code,
        "steps": len(result.steps),
        "latency_s": result.latency_s,
        "cost_usd": result.cost.api_usd,
        "input_tokens_per_call": result.cost.input_tokens / calls,
        "message": result.message[:80],
    }


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--executor", default="jev", choices=["jev", "dom"], help="dom 已废弃，只做对照")
    ap.add_argument("--role", default="dom", help="--executor dom 时用的模型角色")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--max-steps", type=int, default=12)
    ap.add_argument("--concurrency", type=int, default=4)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    load_dotenv(ROOT / ".env")
    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    executor = JevExecutor(gw) if args.executor == "jev" else DomExecutor(gw, role=args.role)
    instructions = load_instructions()
    jobs = [(t, r) for r in range(args.runs) for t in SUBGOAL_TASKS]
    sem = asyncio.Semaphore(args.concurrency)
    rows: list[dict] = []

    async with EnvClient("127.0.0.1:50051") as client:

        async def job(task_id: str, run: int) -> None:
            async with sem:
                row = await run_one(client, gw, executor, task_id, instructions[task_id], args.max_steps, seed=run)
                row["run"] = run
                rows.append(row)
                mark = "✓" if row["success"] else "✗"
                print(
                    f"{mark} {task_id} run{run} {row['status']} {row['steps']} 步 "
                    f"{row['latency_s']:.1f}s ${row['cost_usd']:.5f} {row['message']}",
                    flush=True,
                )

        t0 = time.monotonic()
        await asyncio.gather(*(job(t, r) for t, r in jobs))

    ok = sum(r["success"] for r in rows)
    claimed = sum(r["status"] == "claimed_done" for r in rows)
    false_claims = sum(r["status"] == "claimed_done" and not r["success"] for r in rows)
    model = (
        "jev-latest + " + gw.cfg.roles["jev_text"].model if args.executor == "jev" else gw.cfg.roles[args.role].model
    )
    print(
        f"\n{args.executor} / {model}：成功 {ok}/{len(rows)}（{ok / len(rows):.0%}），"
        f"自报完成 {claimed}/{len(rows)}，误报完成 {false_claims}"
    )
    print(
        f"单次子目标：耗时中位数 {statistics.median(r['latency_s'] for r in rows):.1f}s，"
        f"平均花费 ${statistics.mean(r['cost_usd'] for r in rows):.5f}，"
        f"平均步数 {statistics.mean(r['steps'] for r in rows):.1f}，"
        f"每次调用平均输入 {statistics.mean(r['input_tokens_per_call'] for r in rows):.0f} token；"
        f"总耗时 {time.monotonic() - t0:.0f}s，总花费 ${gw.budget.spent:.4f}"
    )
    by_task: dict[str, list[bool]] = {}
    for r in rows:
        by_task.setdefault(r["task"], []).append(r["success"])
    for t in SUBGOAL_TASKS:
        print(f"  {t}: {sum(by_task[t])}/{len(by_task[t])}")
    if args.out:
        Path(args.out).write_text(json.dumps({"model": model, "rows": rows}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
