from datetime import datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from shop_admin.app import SETTINGS_KEY, create_app
from shop_admin.schema import order_notes, orders, products, refunds
from sqlalchemy import select
from sqlalchemy.engine import Engine

from tests.conftest import RESET_TOKEN
from tests.seed import T0


def rows(db: Engine, table, *where):
    with db.connect() as conn:
        return conn.execute(select(table).where(*where)).mappings().all()


@pytest.mark.parametrize(
    "token, configured, want",
    [
        (RESET_TOKEN, RESET_TOKEN, 200),
        ("", RESET_TOKEN, 404),
        ("wrong", RESET_TOKEN, 404),
        ("", "", 404),
    ],
)
def test_reset_token(db: Engine, token: str, configured: str, want: int) -> None:
    import fakeredis

    c = TestClient(create_app(db, fakeredis.FakeRedis(decode_responses=True), reset_token=configured))
    r = c.post("/__reset", params={"seed": 1}, headers={"X-Reset-Token": token})
    assert r.status_code == want


def test_reset_freezes_time_and_clears_cache(client: TestClient, db: Engine) -> None:
    assert '<div class="num">1</div><div>Orders to Ship' in client.get("/").text
    with db.begin() as conn:
        conn.execute(orders.update().where(orders.c.order_no == "20260311-0001").values(status="completed"))
    assert '<div class="num">1</div><div>Orders to Ship' in client.get("/").text  # still cached
    later = datetime(2026, 4, 1, 8, 30)
    client.post("/__reset", params={"seed": 2, "now": later.isoformat()}, headers={"X-Reset-Token": RESET_TOKEN})
    assert '<div class="num">0</div><div>Orders to Ship' in client.get("/").text
    client.post("/orders/20260310-0002/notes", data={"content": "Follow-up"})
    assert rows(db, order_notes)[0]["created_at"] == later


def test_health(client: TestClient) -> None:
    assert client.get("/__health").json() == {"ok": True}


def test_products_list(client: TestClient) -> None:
    page1 = client.get("/products").text
    assert "Total 12 items, Page 1 / 2" in page1 and "SKU-10" in page1 and "SKU-11" not in page1
    page2 = client.get("/products", params={"page": 2}).text
    assert "SKU-11" in page2 and "SKU-12" in page2
    off = client.get("/products", params={"status": "off"}).text
    assert "Total 4 items" in off
    assert "Total 1 items" in client.get("/products", params={"q": "Product 07"}).text


@pytest.mark.parametrize(
    "form, want_status, want_error",
    [
        ({"sku": "NEW-1", "name": "New Mug", "category": "Drinkware", "price": "9.90", "stock": "5"}, 200, None),
        (
            {"sku": "SKU-01", "name": "Duplicate", "category": "Drinkware", "price": "1", "stock": "1"},
            400,
            "SKU already exists",
        ),
        (
            {"sku": "NEW-2", "name": "", "category": "Drinkware", "price": "1", "stock": "1"},
            400,
            "Please enter a product name",
        ),
        (
            {"sku": "NEW-3", "name": "x", "category": "Drinkware", "price": "1.234", "stock": "1"},
            400,
            "Price must be a non-negative number",
        ),
        (
            {"sku": "NEW-4", "name": "x", "category": "Drinkware", "price": "1", "stock": "-1"},
            400,
            "Stock must be a non-negative integer",
        ),
        (
            {"sku": "NEW-5", "name": "x", "category": "Other", "price": "1", "stock": "1"},
            400,
            "Please select a category",
        ),
    ],
)
def test_create_product(client: TestClient, db: Engine, form: dict, want_status: int, want_error: str | None) -> None:
    r = client.post("/products", data=form | {"status": "on"})
    assert r.status_code == want_status
    if want_error:
        assert want_error in r.text
    else:
        assert "Product created" in r.text
        assert rows(db, products, products.c.sku == "NEW-1")[0]["price"] == Decimal("9.90")


def test_update_and_delete_product(client: TestClient, db: Engine) -> None:
    form = {"name": "Renamed", "category": "Tableware", "price": "3.00", "stock": "7", "status": "off"}
    assert "Product saved" in client.post("/products/SKU-01", data=form).text
    p = rows(db, products, products.c.sku == "SKU-01")[0]
    assert (p["name"], p["category"], p["stock"], p["status"]) == ("Renamed", "Tableware", 7, "off")
    assert client.post("/products/NOPE", data=form).status_code == 404
    assert "Product deleted" in client.post("/products/SKU-01/delete").text
    assert rows(db, products, products.c.sku == "SKU-01") == []


def test_orders_filter(client: TestClient) -> None:
    assert "Total 1 items" in client.get("/orders", params={"status": "paid"}).text
    assert "Total 1 items" in client.get("/orders", params={"date_from": "2026-03-11"}).text
    assert "Total 1 items" in client.get("/orders", params={"date_to": "2026-03-10"}).text
    assert "Total 1 items" in client.get("/orders", params={"q": "Bob Miller"}).text
    assert client.get("/orders/NOPE").status_code == 404


@pytest.mark.parametrize(
    "order_no, action, want_status, want_order_status",
    [
        ("20260311-0001", "ship", 200, "shipped"),
        ("20260311-0001", "cancel", 200, "cancelled"),
        ("20260310-0002", "ship", 409, "shipped"),
    ],
)
def test_order_status_change(
    client: TestClient, db: Engine, order_no: str, action: str, want_status: int, want_order_status: str
) -> None:
    assert client.post(f"/orders/{order_no}/{action}").status_code == want_status
    o = rows(db, orders, orders.c.order_no == order_no)[0]
    assert o["status"] == want_order_status
    if action == "ship" and want_status == 200:
        assert o["shipped_at"] == T0


def test_notes(client: TestClient, db: Engine) -> None:
    assert "Note added" in client.post("/orders/20260311-0001/notes", data={"content": "Urgent"}).text
    note = rows(db, order_notes)[0]
    assert note["content"] == "Urgent"
    client.post(f"/orders/20260311-0001/notes/{note['id']}/delete")
    assert rows(db, order_notes) == []


REFUND = {"item_sku": "MUG-BLUE", "qty": "1", "reason": "Quality Issue", "note": "Damaged", "confirm": "1"}


@pytest.mark.parametrize(
    "form, want_status, want_error",
    [
        (REFUND, 200, None),
        (REFUND | {"qty": "3"}, 400, "Refund quantity must be between 1 and 2"),
        (REFUND | {"confirm": ""}, 400, "Please check the confirmation box"),
        (REFUND | {"reason": "Random"}, 400, "Please select a refund reason"),
        (REFUND | {"item_sku": "NOPE"}, 400, "Please select a product to refund"),
    ],
)
def test_create_refund(client: TestClient, db: Engine, form: dict, want_status: int, want_error: str | None) -> None:
    r = client.post("/orders/20260311-0001/refund", data=form)
    assert r.status_code == want_status
    if want_error:
        assert want_error in r.text
        assert rows(db, refunds) == []
        return
    assert "Refund request submitted" in r.text
    rf = rows(db, refunds)[0]
    assert (rf["refund_no"], rf["item_sku"], rf["qty"], rf["amount"], rf["note"], rf["status"]) == (
        "RF202603110001",
        "MUG-BLUE",
        1,
        Decimal("25.00"),
        "Damaged",
        "pending",
    )


def test_refund_review(client: TestClient, db: Engine) -> None:
    client.post("/orders/20260311-0001/refund", data=REFUND | {"qty": "2"})
    assert client.post("/orders/20260311-0001/refund", data=REFUND).status_code == 400  # no refundable qty left
    assert "Refund rejected" in client.post("/refunds/RF202603110001/reject").text
    assert client.post("/refunds/RF202603110001/approve").status_code == 409
    # Rejected refunds do not count against refundable quantity
    assert client.post("/orders/20260311-0001/refund", data=REFUND).status_code == 200
    assert "Refund approved" in client.post("/refunds/RF202603110002/approve").text
    assert [r["status"] for r in rows(db, refunds)] == ["rejected", "approved"]
    assert "Total 1 items" in client.get("/refunds", params={"status": "approved"}).text


def test_settings(client: TestClient) -> None:
    page = client.get("/settings").text
    assert 'value="Demo Shop"' in page
    r = client.post("/settings", data={"shop_name": "New Shop", "notify_email": "ops@example.com", "notify_app": "1"})
    assert "Settings saved" in r.text
    redis = client.app.state.redis
    assert redis.hgetall(SETTINGS_KEY) == {
        "shop_name": "New Shop",
        "notify_email": "ops@example.com",
        "notify_sms": "0",
        "notify_app": "1",
    }
    bad = client.post("/settings", data={"shop_name": "New Shop", "notify_email": "bad"})
    assert bad.status_code == 400 and "Invalid email format" in bad.text


def test_sales_and_shipping(client) -> None:
    html = client.get("/sales").text
    assert "data-series=" in html and '"day": "2026-03-11", "n": 1' in html and '"day": "2026-02-26"' in html
    day = client.get("/sales/2026-03-10").text
    assert "20260310-0002" in day and "Total 1 orders" in day
    assert client.get("/sales/xx").status_code == 404

    assert '<shop-select name="carrier" value="ZTO Express"' in client.get("/shipping").text
    form = {"carrier": "SF Express", "free_threshold": "Over 199 CNY", "auto_refund": "on"}
    assert "Shipping settings saved" in client.post("/shipping", data=form).text
    html = client.get("/shipping").text
    assert 'value="SF Express"' in html and '<shop-switch name="auto_offshelf" value="off"' in html
    assert client.post("/shipping", data={**form, "carrier": "China Post"}).status_code == 400
