"""GPU 窗口 2：生成 verl 读取的 GRPO 数据集。每行是一个 (任务, seed)，rollout.n 条轨迹共用同一个 seed，组内可比。

  uv run python scripts/rl_dataset.py --split train --seeds 20 --out runs/rl-data/train.parquet
  uv run python scripts/rl_dataset.py --split val --seeds 1 --out runs/rl-data/val.parquet

prompt 只放任务指令：真正的输入（截图、无障碍树）要等 Reset 之后才有，由 PlannerAgentLoop 自己构造。
"""

import argparse
import random
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from reflexarc.data.splits import SPLITS, Manifest
from reflexarc.data.tasks import load_tasks

AGENT_NAME = "reflexarc_planner"


def rows(split: str, seeds: int, shuffle_seed: int) -> list[dict]:
    tasks = load_tasks()
    split_of = Manifest.load().task_splits(tasks)
    ids = sorted(k for k, s in split_of.items() if s == split)
    out = [
        {
            "data_source": "reflexarc",
            "agent_name": AGENT_NAME,
            "prompt": [{"role": "user", "content": tasks[t].instruction}],
            "extra_info": {"index": 0, "task_id": t, "seed": seed, "split": split},
        }
        for seed in range(seeds)
        for t in ids
    ]
    random.Random(shuffle_seed).shuffle(out)
    for i, r in enumerate(out):
        r["extra_info"]["index"] = i
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", choices=SPLITS, default="train")
    ap.add_argument("--seeds", type=int, default=20, help="每个任务用几个 seed")
    ap.add_argument("--shuffle-seed", type=int, default=0)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()
    data = rows(args.split, args.seeds, args.shuffle_seed)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(data), out)
    print(f"{out}：{len(data)} 行，{len({r['extra_info']['task_id'] for r in data})} 个任务 × {args.seeds} 个 seed")


if __name__ == "__main__":
    main()
