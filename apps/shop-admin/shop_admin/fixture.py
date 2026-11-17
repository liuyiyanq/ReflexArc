"""由 seed 确定性生成 fixture 数据：同一 seed 两次生成的每张表完全一致。

数据库部分写入模板 schema（如 tpl_shop_v1），envd 重置时从模板克隆；
Redis 部分写入模板 schema 的 _redis_seed 表，envd 重置 Redis 时按它回填。
"""

import hashlib
import random
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from shop_admin.app import DEFAULT_SETTINGS, SETTINGS_KEY
from shop_admin.schema import metadata, order_items, order_notes, orders, products, redis_seed, refunds

# fixture 时间基准：任务里的“今天”
BASE_TIME = datetime(2026, 3, 11, 10, 0)

COLORS = ["蓝色", "红色", "白色", "黑色", "绿色", "灰色", "粉色", "黄色"]
GOODS = {
    "杯具": [("马克杯", "MUG", 25), ("保温杯", "THERMO", 89), ("玻璃杯", "GLASS", 15)],
    "餐具": [("陶瓷碗", "BOWL", 18), ("餐盘", "PLATE", 22), ("筷子套装", "CHOP", 30)],
    "厨具": [("不粘锅", "PAN", 159), ("砧板", "BOARD", 45), ("汤锅", "POT", 129)],
    "收纳": [("收纳盒", "BOX", 35), ("置物架", "RACK", 99)],
    "家纺": [("毛巾", "TOWEL", 19), ("抱枕", "PILLOW", 49)],
}
SURNAMES = "张王李赵刘陈杨黄周吴徐孙马朱胡郭何林罗高"
GIVEN = [
    "伟",
    "芳",
    "娜",
    "敏",
    "静",
    "丽",
    "强",
    "磊",
    "洋",
    "艳",
    "勇",
    "军",
    "杰",
    "娟",
    "涛",
    "明",
    "超",
    "秀英",
    "华",
    "平",
]
CITIES = [
    "北京市朝阳区",
    "上海市浦东新区",
    "广州市天河区",
    "深圳市南山区",
    "杭州市西湖区",
    "成都市武侯区",
    "武汉市洪山区",
]
STREETS = ["建国路", "人民路", "中山路", "解放路", "长江路", "和平街", "科技园路"]
REASONS = ["质量问题", "发错货", "少件漏发", "不想要了", "其他"]
NOTES = ["客户要求周末送达", "已电话确认地址", "加急处理", "包装需加固", "开具发票", "客户来电催单"]

N_ORDERS = 400


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    data: dict[str, list[dict[str, Any]]] = {t: [] for t in ("products", "orders", "order_items", "refunds")}
    data["order_notes"] = []

    catalog = []
    for category, goods in GOODS.items():
        for name, code, base_price in goods:
            for color in rng.sample(COLORS, 4):
                catalog.append((category, f"{color}{name}", f"{code}-{color_code(color)}", base_price))
    for i, (category, name, sku, base_price) in enumerate(catalog):
        price = Decimal(base_price) + Decimal(rng.randint(-3, 10)) + Decimal("0.90")
        data["products"].append(
            {
                "sku": sku,
                "name": name,
                "category": category,
                "price": price,
                "stock": rng.choice([0, 3, 8, 15, 30, 60, 120, 200]),
                "status": "off" if rng.random() < 0.15 else "on",
                "created_at": BASE_TIME - timedelta(days=180 - i),
            }
        )

    by_day: dict[str, int] = {}
    for _ in range(N_ORDERS):
        created = BASE_TIME - timedelta(days=rng.randint(0, 59), minutes=rng.randint(0, 600))
        day = created.strftime("%Y%m%d")
        by_day[day] = by_day.get(day, 0) + 1
        order_no = f"{day}-{by_day[day]:04d}"
        items = rng.sample(data["products"], rng.choice([1, 1, 1, 2, 2, 3]))
        total = Decimal(0)
        for p in items:
            qty = rng.choice([1, 1, 1, 2, 3])
            total += p["price"] * qty
            data["order_items"].append(
                {"order_no": order_no, "sku": p["sku"], "product_name": p["name"], "unit_price": p["price"], "qty": qty}
            )
        age_days = (BASE_TIME - created).days
        status = order_status(rng, age_days)
        data["orders"].append(
            {
                "order_no": order_no,
                "customer": rng.choice(SURNAMES) + rng.choice(GIVEN),
                "phone": f"1{rng.choice('3589')}{rng.randint(0, 999999999):09d}",
                "address": f"{rng.choice(CITIES)}{rng.choice(STREETS)}{rng.randint(1, 300)}号",
                "status": status,
                "total": total,
                "created_at": created,
                "shipped_at": created + timedelta(hours=rng.randint(4, 48))
                if status in ("shipped", "completed")
                else None,
            }
        )
    # 订单号按日期排好，便于人工核对
    data["orders"].sort(key=lambda o: o["order_no"])

    refundable = [o for o in data["orders"] if o["status"] in ("shipped", "completed")]
    for n, order in enumerate(sorted(rng.sample(refundable, 40), key=lambda o: o["created_at"]), start=1):
        item = rng.choice([i for i in data["order_items"] if i["order_no"] == order["order_no"]])
        created = min(order["created_at"] + timedelta(days=rng.randint(1, 5)), BASE_TIME - timedelta(hours=1))
        status = "pending" if (BASE_TIME - created).days < 3 else rng.choice(["approved", "approved", "rejected"])
        data["refunds"].append(
            {
                "refund_no": f"RF{created:%Y%m%d}{n:04d}",
                "order_no": order["order_no"],
                "item_sku": item["sku"],
                "qty": 1,
                "amount": item["unit_price"],
                "reason": rng.choice(REASONS),
                "note": "",
                "status": status,
                "created_at": created,
                "reviewed_at": None if status == "pending" else created + timedelta(hours=rng.randint(1, 24)),
            }
        )

    for order in rng.sample(data["orders"], 60):
        data["order_notes"].append(
            {
                "order_no": order["order_no"],
                "content": rng.choice(NOTES),
                "created_at": order["created_at"] + timedelta(minutes=rng.randint(5, 120)),
            }
        )
    return data


def generate_redis(seed: int) -> list[dict[str, str]]:
    settings = DEFAULT_SETTINGS | {"shop_name": "悦家生活旗舰店", "notify_email": "service@yuejia.example.com"}
    return [{"key": SETTINGS_KEY, "field": k, "value": v} for k, v in sorted(settings.items())]


def build_template(engine: Engine, seed: int) -> None:
    """在 engine 指向的库里重建全部表并写入 fixture。"""
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    tables = {"products": products, "orders": orders, "order_items": order_items, "refunds": refunds}
    tables["order_notes"] = order_notes
    with engine.begin() as conn:
        for name, table in tables.items():
            conn.execute(insert(table), data[name])
        conn.execute(insert(redis_seed), generate_redis(seed))


def table_hashes(engine: Engine) -> dict[str, str]:
    """逐表按主键排序后计算内容哈希，用于核对 fixture 和重置结果是否一致。"""
    hashes = {}
    with engine.connect() as conn:
        for table in metadata.sorted_tables:
            h = hashlib.sha256()
            for row in conn.execute(select(table).order_by(*table.primary_key.columns)):
                h.update(repr(tuple(normalize(v) for v in row)).encode())
            hashes[table.name] = h.hexdigest()
    return hashes


def normalize(v: Any) -> Any:
    if isinstance(v, Decimal):
        return format(v, ".2f")
    if isinstance(v, datetime):
        return v.isoformat()
    return v


def order_status(rng: random.Random, age_days: int) -> str:
    if age_days <= 1:
        return rng.choice(["paid", "paid", "paid", "cancelled"])
    if age_days <= 7:
        return rng.choice(["paid", "shipped", "shipped", "shipped", "cancelled"])
    return rng.choice(["completed", "completed", "completed", "shipped", "cancelled"])


def color_code(color: str) -> str:
    return {
        "蓝色": "BLUE",
        "红色": "RED",
        "白色": "WHITE",
        "黑色": "BLACK",
        "绿色": "GREEN",
        "灰色": "GRAY",
        "粉色": "PINK",
        "黄色": "YELLOW",
    }[color]
