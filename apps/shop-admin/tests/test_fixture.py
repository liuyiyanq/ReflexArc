from datetime import datetime

import pytest
from shop_admin.fixture import BASE_TIME, build_template, generate, table_hashes
from shop_admin.schema import order_items, orders, products, refunds
from sqlalchemy import create_engine, func, select
from sqlalchemy.engine import Engine


def sqlite_template(seed: int) -> Engine:
    engine = create_engine("sqlite://")
    build_template(engine, seed)
    return engine


def test_same_seed_same_hashes() -> None:
    a, b = table_hashes(sqlite_template(7)), table_hashes(sqlite_template(7))
    assert a == b
    assert set(a) == {"products", "orders", "order_items", "refunds", "order_notes", "_redis_seed"}


def test_different_seed_different_data() -> None:
    a, b = table_hashes(sqlite_template(7)), table_hashes(sqlite_template(8))
    assert a["orders"] != b["orders"]
    assert a["_redis_seed"] == b["_redis_seed"]


@pytest.mark.parametrize("seed", [1, 20260311])
def test_fixture_consistency(seed: int) -> None:
    data = generate(seed)
    order_nos = {o["order_no"] for o in data["orders"]}
    skus = {p["sku"] for p in data["products"]}
    assert len(order_nos) == len(data["orders"]) == 400
    assert len(skus) == len(data["products"])
    assert {i["order_no"] for i in data["order_items"]} == order_nos
    assert {i["sku"] for i in data["order_items"]} <= skus
    for o in data["orders"]:
        items = [i for i in data["order_items"] if i["order_no"] == o["order_no"]]
        assert o["total"] == sum(i["unit_price"] * i["qty"] for i in items)
        assert o["created_at"] <= BASE_TIME
        assert (o["shipped_at"] is not None) == (o["status"] in ("shipped", "completed"))
    for r in data["refunds"]:
        assert r["order_no"] in order_nos
        assert r["created_at"] < BASE_TIME


def test_template_row_counts() -> None:
    engine = sqlite_template(20260311)
    with engine.connect() as conn:
        count = lambda t: conn.execute(select(func.count()).select_from(t)).scalar_one()  # noqa: E731
        assert count(orders) == 400
        assert count(refunds) == 40
        assert count(products) > 0 and count(order_items) >= 400
        latest = conn.execute(select(func.max(orders.c.created_at))).scalar_one()
    assert latest <= datetime(2026, 3, 11, 10, 0)
