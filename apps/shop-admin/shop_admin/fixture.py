"""Deterministic fixture generation from a seed: two runs with the same seed produce identical tables.

Database rows are written to a template schema (e.g. tpl_shop_v1) that envd clones on reset;
Redis entries are stored in the template schema's _redis_seed table and replayed by envd on Redis reset.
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

# Fixture time anchor: "today" in tasks
BASE_TIME = datetime(2026, 3, 11, 10, 0)

COLORS = ["Blue", "Red", "White", "Black", "Green", "Gray", "Pink", "Yellow"]
GOODS = {
    "Drinkware": [("Mug", "MUG", 25), ("Thermos", "THERMO", 89), ("Glass", "GLASS", 15)],
    "Tableware": [("Ceramic Bowl", "BOWL", 18), ("Dinner Plate", "PLATE", 22), ("Chopsticks Set", "CHOP", 30)],
    "Cookware": [("Nonstick Pan", "PAN", 159), ("Cutting Board", "BOARD", 45), ("Soup Pot", "POT", 129)],
    "Storage": [("Storage Box", "BOX", 35), ("Shelf Rack", "RACK", 99)],
    "Home Textiles": [("Towel", "TOWEL", 19), ("Throw Pillow", "PILLOW", 49)],
}
SURNAMES = [
    "Smith",
    "Brown",
    "Miller",
    "Davis",
    "Wilson",
    "Moore",
    "Taylor",
    "Clark",
    "Lewis",
    "Walker",
    "Hall",
    "Allen",
    "Young",
    "King",
    "Wright",
    "Scott",
    "Adams",
    "Baker",
    "Nelson",
    "Carter",
]
GIVEN = [
    "Liam",
    "Emma",
    "Noah",
    "Olivia",
    "Ethan",
    "Sophia",
    "Mason",
    "Lucas",
    "Ava",
    "Mia",
    "Logan",
    "Caleb",
    "Jacob",
    "Chloe",
    "Owen",
    "Henry",
    "Ryan",
    "Grace",
    "Nora",
    "Evan",
]
CITIES = [
    "Chaoyang District, Beijing",
    "Pudong New Area, Shanghai",
    "Tianhe District, Guangzhou",
    "Nanshan District, Shenzhen",
    "Xihu District, Hangzhou",
    "Wuhou District, Chengdu",
    "Hongshan District, Wuhan",
]
STREETS = ["Jianguo Rd", "Renmin Rd", "Zhongshan Rd", "Jiefang Rd", "Changjiang Rd", "Heping St", "Keyuan Rd"]
REASONS = ["Quality Issue", "Wrong Item", "Missing Item", "No Longer Needed", "Other"]
NOTES = [
    "Customer requested weekend delivery",
    "Address confirmed by phone",
    "Urgent processing",
    "Reinforce packaging",
    "Invoice required",
    "Customer called to follow up",
]

N_ORDERS = 400


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    data: dict[str, list[dict[str, Any]]] = {t: [] for t in ("products", "orders", "order_items", "refunds")}
    data["order_notes"] = []

    catalog = []
    for category, goods in GOODS.items():
        for name, code, base_price in goods:
            for color in rng.sample(COLORS, 4):
                catalog.append((category, f"{color} {name}", f"{code}-{color_code(color)}", base_price))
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
        surname = rng.choice(SURNAMES)
        given = rng.choice(GIVEN)
        phone = f"1{rng.choice('3589')}{rng.randint(0, 999999999):09d}"
        city = rng.choice(CITIES)
        street = rng.choice(STREETS)
        street_no = rng.randint(1, 300)
        data["orders"].append(
            {
                "order_no": order_no,
                "customer": f"{given} {surname}",
                "phone": phone,
                "address": f"{street_no} {street}, {city}",
                "status": status,
                "total": total,
                "created_at": created,
                "shipped_at": created + timedelta(hours=rng.randint(4, 48))
                if status in ("shipped", "completed")
                else None,
            }
        )
    # Sort order numbers chronologically for easier manual inspection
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
    settings = DEFAULT_SETTINGS | {"shop_name": "Yuejia Home Flagship", "notify_email": "service@yuejia.example.com"}
    return [{"key": SETTINGS_KEY, "field": k, "value": v} for k, v in sorted(settings.items())]


def build_template(engine: Engine, seed: int) -> None:
    """Rebuild all tables in the target database and populate fixture data."""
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
    """Compute per-table content hashes ordered by primary key to verify fixture and reset consistency."""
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
        "Blue": "BLUE",
        "Red": "RED",
        "White": "WHITE",
        "Black": "BLACK",
        "Green": "GREEN",
        "Gray": "GRAY",
        "Pink": "PINK",
        "Yellow": "YELLOW",
    }[color]
