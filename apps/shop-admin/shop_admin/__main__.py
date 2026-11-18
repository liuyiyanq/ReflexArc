"""命令行：生成模板 schema、计算数据哈希。

python -m shop_admin build-template --server mysql+pymysql://root:pw@127.0.0.1:3306 --name tpl_shop_v1
python -m shop_admin hash --url mysql+pymysql://root:pw@127.0.0.1:3306/tpl_shop_v1
"""

import argparse
import json
import re

from sqlalchemy import create_engine, text

from shop_admin.fixture import build_template, table_hashes

# fixture 版本与它的 seed 一一对应；改了生成逻辑或表结构就升版本号
FIXTURES = {"tpl_shop_v1": 20260311}


def main() -> None:
    ap = argparse.ArgumentParser(prog="shop_admin")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build-template", help="重建模板 schema 并写入 fixture")
    b.add_argument("--server", required=True, help="不带库名的 MySQL 连接串")
    b.add_argument("--name", default="tpl_shop_v1", choices=sorted(FIXTURES))
    h = sub.add_parser("hash", help="输出逐表数据哈希")
    h.add_argument("--url", required=True)
    args = ap.parse_args()

    if args.cmd == "build-template":
        if not re.fullmatch(r"tpl_[a-z0-9_]+", args.name):
            raise SystemExit("模板名不合法")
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
