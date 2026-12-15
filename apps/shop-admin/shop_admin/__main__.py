"""CLI: generate template schema and compute table data hashes.

python -m shop_admin build-template --server mysql+pymysql://root:pw@127.0.0.1:3306 --name tpl_shop_v1
python -m shop_admin hash --url mysql+pymysql://root:pw@127.0.0.1:3306/tpl_shop_v1
"""

import argparse
import json
import re

from sqlalchemy import create_engine, text

from shop_admin.fixture import build_template, table_hashes

# Each fixture version maps 1-to-1 to its seed; bump version whenever generation logic or schema changes.
FIXTURES = {"tpl_shop_v1": 20260311}


def main() -> None:
    ap = argparse.ArgumentParser(prog="shop_admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-template", help="Rebuild the template schema and populate fixture data")
    b.add_argument("--server", required=True, help="MySQL connection URL without a database name")
    b.add_argument("--name", default="tpl_shop_v1", choices=sorted(FIXTURES))
    h = sub.add_parser("hash", help="Print per-table data hashes")
    h.add_argument("--url", required=True)
    args = ap.parse_args()

    if args.cmd == "build-template":
        if not re.fullmatch(r"tpl_[a-z0-9_]+", args.name):
            raise SystemExit("Invalid template name")
        server = create_engine(args.server)
        with server.begin() as conn:
            conn.execute(text(f"CREATE DATABASE IF NOT EXISTS `{args.name}` CHARACTER SET utf8mb4"))
        engine = create_engine(f"{args.server.rstrip('/')}/{args.name}")
        build_template(engine, FIXTURES[args.name])
        print(json.dumps(table_hashes(engine), indent=2))
    else:
        print(json.dumps(table_hashes(create_engine(args.url)), indent=2))


if __name__ == "__main__":
    main()
