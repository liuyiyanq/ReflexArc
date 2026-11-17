"""数据管线命令行。

uv run python scripts/data.py compact runs/bench-m2/rule runs/bench-m2/fast --out data/m2
uv run python scripts/data.py query data/m2 "SELECT app, avg(success::INT) FROM episodes GROUP BY app"
"""

import argparse
import random
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data import dataset
from reflexarc.data.attribution import summarize
from reflexarc.data.pipeline import compact, connect
from reflexarc.data.writer import read_episodes

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compact", help="脱敏、去重后压成 Parquet")
    c.add_argument("runs", nargs="+", help="轨迹目录（含 episodes.jsonl）")
    c.add_argument("--out", required=True)
    c.add_argument("--no-dedup", action="store_true", help="RL 训练数据不去重")
    a = sub.add_parser("attribute", help="失败归因：各类别占比，导出未归因样本和人工复核样本")
    a.add_argument("runs", nargs="+")
    a.add_argument("--out", required=True)
    a.add_argument("--review", type=int, default=30, help="随机抽多少条失败轨迹供人工复核")
    v = sub.add_parser("version", help="按筛选条件生成不可变的数据集版本")
    v.add_argument("data_dir", help="compact 产出的目录")
    v.add_argument("--where", default="TRUE", help="对 episodes 表的 SQL 筛选条件")
    s_ = sub.add_parser("show", help="查看数据集版本")
    s_.add_argument("version")
    q = sub.add_parser("query", help="用 DuckDB 查询 Parquet")
    q.add_argument("data_dir")
    q.add_argument("sql")
    args = ap.parse_args()

    if args.cmd == "compact":
        # 读 .env 是为了把真实 key 的值也加入脱敏名单
        load_dotenv(ROOT / ".env")
        episodes = [ep for r in args.runs for ep in read_episodes(Path(r))]
        stats = compact(episodes, Path(args.out), dedup=not args.no_dedup)
        print(f"读入 {stats['input']} 条轨迹，保留 {stats['kept']} 条，{stats['turns']} 个回合，写入 {args.out}")
    elif args.cmd == "attribute":
        episodes = [ep for r in args.runs for ep in read_episodes(Path(r))]
        counts, failures = summarize(episodes)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        total = sum(counts.values())
        lines = [
            "# 失败归因",
            "",
            f"轨迹 {total} 条，失败 {len(failures)} 条。",
            "",
            "| 类别 | 条数 | 占失败的比例 |",
            "|---|---|---|",
        ]
        for cat in ("env", "exec", "plan", "unattributed"):
            lines.append(f"| {cat} | {counts[cat]} | {counts[cat] / max(1, len(failures)):.0%} |")
        lines += ["", "## 各类原因", "", "| 类别 | 原因 | 条数 |", "|---|---|---|"]
        reasons = Counter((f.category, f.reason.split("：")[0].split("「")[0]) for _, f in failures)
        lines += [f"| {c} | {r} | {n} |" for (c, r), n in reasons.most_common()]
        rng = random.Random(0)
        sample = rng.sample(failures, min(args.review, len(failures)))
        lines += [
            "",
            f"## 人工复核样本（随机 {len(sample)} 条）",
            "",
            "| 任务 | 策略 | 归因 | 原因 | 执行器调用 | 合理？ |",
            "|---|---|---|---|---|---|",
        ]
        for ep, f in sample:
            calls = " → ".join(f"{t.exec_call.executor}:{t.exec_call.status}" for t in ep.turns if t.exec_call)
            lines.append(f"| {ep.task_id} | {ep.model_ckpt} | {f.category} | {f.reason[:60]} | {calls} |  |")
        (out / "attribution.md").write_text("\n".join(lines) + "\n")
        with (out / "unattributed.jsonl").open("w") as fh:
            for ep, f in failures:
                if f.category == "unattributed":
                    fh.write(ep.model_dump_json() + "\n")
        print("\n".join(lines[: 8 + 4]))
    elif args.cmd == "version":
        m = dataset.create(Path(args.data_dir), args.where)
        print(
            f"{m.version}：{len(m.episodes)} 条轨迹，环境 {', '.join(m.env_versions)}，代码 {', '.join(m.code_commits)}"
        )
    elif args.cmd == "show":
        m = dataset.read_manifest(args.version)
        eps = dataset.load(args.version)
        ok = sum(e.success for e in eps)
        print(f"{m.version}：来源 {m.source}，条件 {m.where}；{len(eps)} 条轨迹（成功 {ok}），内容校验通过")
    else:
        print(connect(Path(args.data_dir)).sql(args.sql))


if __name__ == "__main__":
    main()
