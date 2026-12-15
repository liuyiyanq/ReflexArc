"""VER-03: generate counterfactual negative samples from a Verifier sample set for training (TrainConfig.augment).

  uv run python scripts/ver_counterfactual.py runs/ver02/samples.jsonl \
      --shots runs/ver01-jev/teacher runs/ver01-jev/rule --out runs/ver03-cf

Candidates are samples where the executor claimed_done and actually succeeded: all whole-task dispatches are
kept, and the rest are randomly sampled up to --n total. A text model rewrites the subgoal, the teacher
reviews the screenshots, and only samples judged "no" by the teacher are kept. Validation-task samples are
filtered out during training, so no split filtering is applied here.
"""

import argparse
import asyncio
import hashlib
import json
import random
from collections import Counter
from pathlib import Path

from dotenv import load_dotenv

from reflexarc.data.writer import screenshot_path
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.verifier.counterfactual import parse_rewrite, rewrite_prompt
from reflexarc.verifier.labels import VerifierSample, parse_teacher, read_jsonl, teacher_prompt, write_jsonl

ROOT = Path(__file__).resolve().parents[1]


def pick(samples: list[VerifierSample], n: int, seed: int) -> list[VerifierSample]:
    pos = [s for s in samples if s.label == 1 and s.status == "claimed_done"]
    whole = [s for s in pos if s.subgoal == s.instruction]
    rest = [s for s in pos if s.subgoal != s.instruction]
    return whole + random.Random(seed).sample(rest, max(0, min(len(rest), n - len(whole))))


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("samples")
    ap.add_argument("--shots", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--n", type=int, default=600)
    ap.add_argument("--rewrite-role", default="jev_text")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--seed", type=int, default=0)
    args = ap.parse_args()
    load_dotenv(ROOT / ".env")

    gw = Gateway(GatewayConfig.load(ROOT / "configs" / "models.yaml"))
    sem = asyncio.Semaphore(args.concurrency)
    roots = [Path(p) for p in args.shots]
    stats = Counter()

    async def one(s: VerifierSample) -> VerifierSample | None:
        async with sem:
            try:
                r = await gw.chat(args.rewrite_role, rewrite_prompt(s), max_tokens=400)
                cf = parse_rewrite(r.text, s)
                if cf is None:
                    stats["rewrite_skipped"] += 1
                    return None
                root = next(p for p in roots if screenshot_path(p, cf.after_ref).exists())
                verdict = parse_teacher((await gw.chat("teacher", teacher_prompt(cf, root), max_tokens=5)).text)
            except Exception as e:  # single-item failure should not abort the batch
                stats[f"call_failed:{type(e).__name__}"] += 1
                return None
            stats[f"teacher={verdict}"] += 1
            if verdict != 0:
                return None
            cf.label, cf.label_source = 0, "counterfactual"
            return cf

    candidates = pick(read_jsonl(Path(args.samples)), args.n, args.seed)
    kept = [x for x in await asyncio.gather(*(one(s) for s in candidates)) if x is not None]
    out = Path(args.out)
    write_jsonl(kept, out / "samples.jsonl")
    manifest = {
        "version": f"cf-{hashlib.sha256((out / 'samples.jsonl').read_bytes()).hexdigest()[:12]}",
        "source": args.samples,
        "candidates": len(candidates),
        "whole_task_candidates": sum(s.subgoal == s.instruction for s in candidates),
        "kept": len(kept),
        "stats": dict(stats),
        "cost_usd": round(gw.budget.spent, 4),
    }
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2))
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
