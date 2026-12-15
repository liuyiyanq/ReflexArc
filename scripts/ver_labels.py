"""VER-02: build Verifier training samples from cold-start trajectories, have the teacher offline-label samples
that do not align with milestones, draw a human spot-check subset, and write a versioned Verifier dataset.

  uv run python scripts/ver_labels.py runs/ver01/teacher runs/ver01/rule --out runs/ver02
  uv run python scripts/ver_labels.py runs/ver01/teacher runs/ver01/rule --splits val test --out runs/ver02-heldout

Uses only tasks in the specified splits from apps/splits.yaml (default: train); val/test samples are built
as a separate held-out set.
"""

import argparse
import asyncio
import hashlib
import json
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data.splits import SPLITS, Manifest
from reflexarc.data.tasks import load_tasks
from reflexarc.data.writer import read_episodes
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.verifier.labels import build_samples, spot_check_sample, teacher_label, write_jsonl

ROOT = Path(__file__).resolve().parents[1]


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("runs", nargs="+")
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-teacher", action="store_true", help="skip teacher labeling and print stats only")
    ap.add_argument("--splits", nargs="+", choices=SPLITS, default=["train"], help="use tasks from these splits only")
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")

    tasks = load_tasks()
    split_of = Manifest.load().task_splits(tasks)
    all_samples = []
    for run in args.runs:
        episodes = [e for e in read_episodes(Path(run)) if split_of.get(e.task_id) in args.splits]
        samples = build_samples(episodes, tasks)
        pending = sum(s.label is None for s in samples)
        if pending and not args.no_teacher:
            gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
            n = await teacher_label(samples, gw, Path(run))
            print(f"{run}: teacher labeled {n}/{pending} items, cost ${gw.budget.spent:.4f}")
        all_samples += samples

    labeled = [s for s in all_samples if s.label is not None]
    out = Path(args.out)
    write_jsonl(labeled, out / "samples.jsonl")
    spot = spot_check_sample(labeled)
    write_jsonl(spot, out / "spot_check.jsonl")
    digest = hashlib.sha256((out / "samples.jsonl").read_bytes()).hexdigest()[:12]
    manifest = {
        "version": f"ver-{digest}",
        "runs": [Path(r).resolve().as_posix() for r in args.runs],
        "splits": args.splits,
        "tasks": len({s.task_id for s in labeled}),
        "samples": len(labeled),
        "positives": sum(s.label for s in labeled),
        "hard_negatives": sum(s.hard_negative for s in labeled),
        "label_sources": dict(Counter(s.label_source for s in labeled)),
        "unlabeled": len(all_samples) - len(labeled),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(json.dumps(manifest, ensure_ascii=False, indent=2))
    shots = " ".join(args.runs)
    print(
        f"Spot-check sample ({len(spot)} items): "
        f"uv run python scripts/spot_check.py {out}/spot_check.jsonl --shots {shots}"
    )


if __name__ == "__main__":
    asyncio.run(main())
