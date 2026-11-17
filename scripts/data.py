"""数据管线命令行。

uv run python scripts/data.py compact runs/bench-m2/rule runs/bench-m2/fast --out data/m2
uv run python scripts/data.py query data/m2 "SELECT app, avg(success::INT) FROM episodes GROUP BY app"
"""

import argparse
from pathlib import Path

from dotenv import load_dotenv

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
    else:
        print(connect(Path(args.data_dir)).sql(args.sql))


if __name__ == "__main__":
    main()
