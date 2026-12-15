"""Deterministically generate dashboard data from a seed.

Produces 12 months of daily revenue, regional revenue, alert rules, and initial annotations.
"""

import calendar
import hashlib
import random
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from dashboard.schema import alerts, annotations, daily, metadata, monthly, regions

BASE_TIME = datetime(2026, 3, 31, 18, 0)
MONTHS = [f"{y}-{m:02d}" for y, m in [(2025, m) for m in range(4, 13)] + [(2026, m) for m in range(1, 4)]]
REGIONS = ["East", "South", "North", "Southwest", "Central", "Northeast"]
ALERTS = [
    ("High Refund Rate", "refund_rate", 5, 1),
    ("Sudden Order Drop", "orders_drop", 30, 0),
    ("Daily Revenue Floor", "daily_revenue_min", 5000, 1),
    ("AOV Anomaly", "aov_shift", 20, 1),
    ("Low Stock Alert", "stock_low", 50, 0),
    ("Payment Failure Rate", "payment_fail", 3, 1),
]


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    data: dict[str, list[dict[str, Any]]] = {"monthly": [], "daily": [], "regions": [], "alerts": [], "annotations": []}
    # Monthly trend: upward overall with seasonal variation; ensure each month has distinct total revenue
    trend = {m: 1 + 0.04 * i + rng.uniform(-0.12, 0.12) for i, m in enumerate(MONTHS)}
    for m in MONTHS:
        y, mo = map(int, m.split("-"))
        days = calendar.monthrange(y, mo)[1]
        total, orders = Decimal(0), 0
        for d in range(1, days + 1):
            day = date(y, mo, d)
            weekend = 1.25 if day.weekday() >= 5 else 1.0
            rev = Decimal(round(8000 * trend[m] * weekend * rng.uniform(0.75, 1.25), 2)).quantize(Decimal("0.01"))
            n = int(rev / Decimal(rng.uniform(85, 115)))
            data["daily"].append({"day": day, "month": m, "revenue": rev, "orders": n})
            total += rev
            orders += n
        data["monthly"].append(
            {
                "month": m,
                "revenue": total,
                "orders": orders,
                "refunds": int(orders * rng.uniform(0.02, 0.06)),
                "anomaly": 1 if m == "2025-08" else 0,
            }
        )
    shares = sorted((rng.uniform(0.5, 3.0) for _ in REGIONS), reverse=True)
    total_rev = sum(r["revenue"] for r in data["monthly"])
    s = sum(shares)
    for name, share in zip(REGIONS, shares, strict=True):
        rev = (total_rev * Decimal(share / s)).quantize(Decimal("0.01"))
        data["regions"].append({"name": name, "revenue": rev, "key_region": 1 if name == "East" else 0})
    for i, (name, metric, threshold, enabled) in enumerate(ALERTS, start=1):
        data["alerts"].append({"id": i, "name": name, "metric": metric, "threshold": threshold, "enabled": enabled})
    notes = [
        (date(2025, 11, 11), "Double 11 Sale"),
        (date(2025, 12, 12), "Year-End Sale"),
        (date(2026, 1, 1), "New Year"),
    ]
    for day, content in notes:
        data["annotations"].append({"day": day, "content": content, "created_at": BASE_TIME - timedelta(days=60)})
    return data


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    with engine.begin() as conn:
        for table in (monthly, daily, regions, alerts, annotations):
            conn.execute(insert(table), data[table.name])


def table_hashes(engine: Engine) -> dict[str, str]:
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
    if isinstance(v, date | datetime):
        return v.isoformat()
    return v
