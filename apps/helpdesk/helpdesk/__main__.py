"""CLI: build template schema and compute data hashes.

python -m helpdesk build-template --server mysql+pymysql://root:pw@127.0.0.1:3306
"""

import argparse
import json
import re

from sqlalchemy import create_engine, text

from helpdesk.fixture import build_template, table_hashes

FIXTURES = {"tpl_helpdesk_v1": 20260512, "tpl_helpdesk_v2": 20260512}


def main() -> None:
    ap = argparse.ArgumentParser(prog="helpdesk")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-template")
    b.add_argument("--server", required=True)
    b.add_argument("--name", default="tpl_helpdesk_v1", choices=sorted(FIXTURES))
    h = sub.add_parser("hash")
    h.add_argument("--url", required=True)
    args = ap.parse_args()
    if args.cmd == "build-template":
        if not re.fullmatch(r"tpl_[a-z0-9_]+", args.name):
            raise SystemExit("Invalid template name")
        with create_engine(args.server).begin() as conn:
            conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{args.name}` CHARACTER SET utf8mb4"))
        engine = create_engine(f"{args.server.rstrip('/')}/{args.name}")
        build_template(engine, FIXTURES[args.name])
        print(json.dumps(table_hashes(engine), indent=2))
    else:
        print(json.dumps(table_hashes(create_engine(args.url)), indent=2))


if __name__ == "__main__":
    main()
