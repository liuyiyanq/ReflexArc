"""Generate and validate the task split manifest (apps/splits.yaml).

uv run python scripts/splits.py build [--held-out portal]   Regenerate the manifest
uv run python scripts/splits.py check                       Validate manifest matches tasks with no template overlap
"""

import argparse
import sys
from collections import Counter

from reflexarc.data.splits import SPLITS, Manifest, build, check
from reflexarc.data.tasks import load_tasks


def summary(manifest: Manifest, tasks) -> str:
    split_of = manifest.task_splits(tasks)
    count = Counter((tasks[t].app, s) for t, s in split_of.items())
    apps = sorted({t.app for t in tasks.values()})
    lines = ["| App | " + " | ".join(SPLITS) + " | Total |", "|---" * (len(SPLITS) + 2) + "|"]
    for app in apps + ["Total"]:
        row = [sum(n for (a, s), n in count.items() if s == sp and app in (a, "Total")) for sp in SPLITS]
        lines.append(f"| {app} | " + " | ".join(map(str, row)) + f" | {sum(row)} |")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--held-out", nargs="+", default=["portal"])
    sub.add_parser("check")
    args = ap.parse_args()
    tasks = load_tasks()
    if args.cmd == "build":
        manifest = build(tasks, args.held_out)
        manifest.dump()
    else:
        manifest = Manifest.load()
    errors = check(manifest, tasks)
    for e in errors:
        print(f"✗ {e}", file=sys.stderr)
    if errors:
        sys.exit(1)
    print(summary(manifest, tasks))


if __name__ == "__main__":
    main()
