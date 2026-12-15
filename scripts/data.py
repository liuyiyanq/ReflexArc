"""Data pipeline CLI.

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
    c = sub.add_parser("compact", help="Sanitize, deduplicate, and compact into Parquet")
    c.add_argument("runs", nargs="+", help="Trajectory directories (containing episodes.jsonl)")
    c.add_argument("--out", required=True)
    c.add_argument("--no-dedup", action="store_true", help="Do not deduplicate RL training data")
    a = sub.add_parser(
        "attribute", help="Failure attribution: category shares, export unattributed and human-review samples"
    )
    a.add_argument("runs", nargs="+")
    a.add_argument("--out", required=True)
    a.add_argument("--review", type=int, default=30, help="Number of random failed episodes to sample for review")
    v = sub.add_parser("version", help="Create an immutable dataset version using a filter condition")
    v.add_argument("data_dir", help="Output directory from compact")
    v.add_argument("--where", default="TRUE", help="SQL WHERE filter on the episodes table")
    s_ = sub.add_parser("show", help="Inspect a dataset version")
    s_.add_argument("version")
    q = sub.add_parser("query", help="Query Parquet files with DuckDB")
    q.add_argument("data_dir")
    q.add_argument("sql")
    args = ap.parse_args()

    if args.cmd == "compact":
        # Load .env so real API key values are also included in the redaction list
        load_dotenv(ROOT / ".env")
        episodes = [ep for r in args.runs for ep in read_episodes(Path(r))]
        stats = compact(episodes, Path(args.out), dedup=not args.no_dedup)
        print(f"Loaded {stats['input']} episodes, kept {stats['kept']}, {stats['turns']} turns, wrote to {args.out}")
    elif args.cmd == "attribute":
        episodes = [ep for r in args.runs for ep in read_episodes(Path(r))]
        counts, failures = summarize(episodes)
        out = Path(args.out)
        out.mkdir(parents=True, exist_ok=True)
        total = sum(counts.values())
        lines = [
            "# Failure Attribution",
            "",
            f"{total} episodes, {len(failures)} failures.",
            "",
            "| Category | Count | Share of Failures |",
            "|---|---|---|",
        ]
        for cat in ("env", "exec", "plan", "unattributed"):
            lines.append(f"| {cat} | {counts[cat]} | {counts[cat] / max(1, len(failures)):.0%} |")
        lines += ["", "## Reasons by Category", "", "| Category | Reason | Count |", "|---|---|---|"]
        reasons = Counter((f.category, f.reason.split(":")[0].split('"')[0].strip()) for _, f in failures)
        lines += [f"| {c} | {r} | {n} |" for (c, r), n in reasons.most_common()]
        rng = random.Random(0)
        sample = rng.sample(failures, min(args.review, len(failures)))
        lines += [
            "",
            f"## Human Review Sample ({len(sample)} random episodes)",
            "",
            "| Task | Policy | Category | Reason | Executor Calls | Reasonable? |",
            "|---|---|---|---|---|---|",
        ]
        for ep, f in sample:
            calls = " -> ".join(f"{t.exec_call.executor}:{t.exec_call.status}" for t in ep.turns if t.exec_call)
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
            f"{m.version}: {len(m.episodes)} episodes, "
            f"env {', '.join(m.env_versions)}, code {', '.join(m.code_commits)}"
        )
    elif args.cmd == "show":
        m = dataset.read_manifest(args.version)
        eps = dataset.load(args.version)
        ok = sum(e.success for e in eps)
        print(
            f"{m.version}: source {m.source}, where {m.where}; "
            f"{len(eps)} episodes ({ok} succeeded), integrity check passed"
        )
    else:
        print(connect(Path(args.data_dir)).sql(args.sql))


if __name__ == "__main__":
    main()
