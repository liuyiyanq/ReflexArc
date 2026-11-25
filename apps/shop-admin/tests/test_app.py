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
    assert '<div class="num">1</div><div>待发货订单' in client.get("/").text
    with db.begin() as conn:
        conn.execute(orders.update().where(orders.c.order_no == "20260311-0001").values(status="completed"))
    assert '<div class="num">1</div><div>待发货订单' in client.get("/").text  # 仍是缓存值
    later = datetime(2026, 4, 1, 8, 30)
    client.post("/__reset", params={"seed": 2, "now": later.isoformat()}, headers={"X-Reset-Token": RESET_TOKEN})
    assert '<div class="num">0</div><div>待发货订单' in client.get("/").text
    client.post("/orders/20260310-0002/notes", data={"content": "回访"})
    assert rows(db, order_notes)[0]["created_at"] == later


def test_health(client: TestClient) -> None:
    assert client.get("/__health").json() == {"ok": True}


def test_products_list(client: TestClient) -> None:
    page1 = client.get("/products").text
    assert "共 12 条，第 1 / 2 页" in page1 and "SKU-10" in page1 and "SKU-11" not in page1
    page2 = client.get("/products", params={"page": 2}).text
    assert "SKU-11" in page2 and "SKU-12" in page2
    off = client.get("/products", params={"status": "off"}).text
    assert "共 4 条" in off
    assert "共 1 条" in client.get("/products", params={"q": "商品07"}).text


@pytest.mark.parametrize(
    "form, want_status, want_error",
    [
        ({"sku": "NEW-1", "name": "新杯子", "category": "杯具", "price": "9.90", "stock": "5"}, 200, None),
        ({"sku": "SKU-01", "name": "重复", "category": "杯具", "price": "1", "stock": "1"}, 400, "SKU 已存在"),
        ({"sku": "NEW-2", "name": "", "category": "杯具", "price": "1", "stock": "1"}, 400, "请填写商品名称"),
        ({"sku": "NEW-3", "name": "x", "category": "杯具", "price": "1.234", "stock": "1"}, 400, "价格须为非负数"),
        ({"sku": "NEW-4", "name": "x", "category": "杯具", "price": "1", "stock": "-1"}, 400, "库存须为非负整数"),
        ({"sku": "NEW-5", "name": "x", "category": "其他", "price": "1", "stock": "1"}, 400, "请选择分类"),
    ],
)
def test_create_product(client: TestClient, db: Engine, form: dict, want_status: int, want_error: str | None) -> None:
    r = client.post("/products", data=form | {"status": "on"})
    assert r.status_code == want_status
    if want_error:
        assert want_error in r.text
    else:
        assert "商品已创建" in r.text
        assert rows(db, products, products.c.sku == "NEW-1")[0]["price"] == Decimal("9.90")


def test_update_and_delete_product(client: TestClient, db: Engine) -> None:
    form = {"name": "改名", "category": "餐具", "price": "3.00", "stock": "7", "status": "off"}
    assert "商品已保存" in client.post("/products/SKU-01", data=form).text
    p = rows(db, products, products.c.sku == "SKU-01")[0]
    assert (p["name"], p["category"], p["stock"], p["status"]) == ("改名", "餐具", 7, "off")
    assert client.post("/products/NOPE", data=form).status_code == 404
    assert "商品已删除" in client.post("/products/SKU-01/delete").text
    assert rows(db, products, products.c.sku == "SKU-01") == []


def test_orders_filter(client: TestClient) -> None:
    assert "共 1 条" in client.get("/orders", params={"status": "paid"}).text
    assert "共 1 条" in client.get("/orders", params={"date_from": "2026-03-11"}).text
    assert "共 1 条" in client.get("/orders", params={"date_to": "2026-03-10"}).text
    assert "共 1 条" in client.get("/orders", params={"q": "李四"}).text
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
    assert "备注已添加" in client.post("/orders/20260311-0001/notes", data={"content": "加急"}).text
    note = rows(db, order_notes)[0]
    assert note["content"] == "加急"
    client.post(f"/orders/20260311-0001/notes/{note['id']}/delete")
    assert rows(db, order_notes) == []


REFUND = {"item_sku": "MUG-BLUE", "qty": "1", "reason": "质量问题", "note": "破损", "confirm": "1"}


@pytest.mark.parametrize(
    "form, want_status, want_error",
    [
        (REFUND, 200, None),
        (REFUND | {"qty": "3"}, 400, "退款数量须在 1 到 2 之间"),
        (REFUND | {"confirm": ""}, 400, "请勾选确认"),
        (REFUND | {"reason": "随便"}, 400, "请选择退款原因"),
        (REFUND | {"item_sku": "NOPE"}, 400, "请选择退款商品"),
    ],
)
def test_create_refund(client: TestClient, db: Engine, form: dict, want_status: int, want_error: str | None) -> None:
    r = client.post("/orders/20260311-0001/refund", data=form)
    assert r.status_code == want_status
    if want_error:
        assert want_error in r.text
        assert rows(db, refunds) == []
        return
    assert "退款申请已提交" in r.text
    rf = rows(db, refunds)[0]
    assert (rf["refund_no"], rf["item_sku"], rf["qty"], rf["amount"], rf["note"], rf["status"]) == (
        "RF202603110001",
        "MUG-BLUE",
        1,
        Decimal("25.00"),
        "破损",
        "pending",
    )


def test_refund_review(client: TestClient, db: Engine) -> None:
    client.post("/orders/20260311-0001/refund", data=REFUND | {"qty": "2"})
    assert client.post("/orders/20260311-0001/refund", data=REFUND).status_code == 400  # 已无可退数量
    assert "退款已拒绝" in client.post("/refunds/RF202603110001/reject").text
    assert client.post("/refunds/RF202603110001/approve").status_code == 409
    # 被拒绝的退款不占可退数量
    assert client.post("/orders/20260311-0001/refund", data=REFUND).status_code == 200
    assert "退款已同意" in client.post("/refunds/RF202603110002/approve").text
    assert [r["status"] for r in rows(db, refunds)] == ["rejected", "approved"]
    assert "共 1 条" in client.get("/refunds", params={"status": "approved"}).text


def test_settings(client: TestClient) -> None:
    page = client.get("/settings").text
    assert 'value="示例小店"' in page
    r = client.post("/settings", data={"shop_name": "新店", "notify_email": "ops@example.com", "notify_app": "1"})
    assert "设置已保存" in r.text
    redis = client.app.state.redis
    assert redis.hgetall(SETTINGS_KEY) == {
        "shop_name": "新店",
        "notify_email": "ops@example.com",
        "notify_sms": "0",
        "notify_app": "1",
    }
    bad = client.post("/settings", data={"shop_name": "新店", "notify_email": "bad"})
    assert bad.status_code == 400 and "邮箱格式不正确" in bad.text


def test_sales_and_shipping(client) -> None:
    html = client.get("/sales").text
    assert "data-series=" in html and '"day": "2026-03-11", "n": 1' in html and '"day": "2026-02-26"' in html
    day = client.get("/sales/2026-03-10").text
    assert "20260310-0002" in day and "共 1 单" in day
    assert client.get("/sales/xx").status_code == 404

    assert '<shop-select name="carrier" value="中通快递"' in client.get("/shipping").text
    form = {"carrier": "顺丰速运", "free_threshold": "满 199 元", "auto_refund": "on"}
    assert "物流设置已保存" in client.post("/shipping", data=form).text
    html = client.get("/shipping").text
    assert 'value="顺丰速运"' in html and '<shop-switch name="auto_offshelf" value="off"' in html
    assert client.post("/shipping", data={**form, "carrier": "邮政"}).status_code == 400
