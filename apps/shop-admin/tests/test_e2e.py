"""端到端测试：用 Playwright 操作容器里的 shop-admin，数据在 MySQL 和 Redis 上核对。

由 scripts/e2e.sh 启动容器并设置环境变量后运行；没有设置 SHOP_E2E_URL 时跳过。
"""

import os
from collections.abc import Iterator

import pytest
import redis
from playwright.sync_api import Page, expect, sync_playwright
from shop_admin.app import SETTINGS_KEY
from shop_admin.schema import order_notes, orders, products, refunds
from sqlalchemy import create_engine, select
from sqlalchemy.engine import Engine

from tests.seed import T0, seed

URL = os.environ.get("SHOP_E2E_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="需要 scripts/e2e.sh 启动的环境")


@pytest.fixture(scope="module")
def db() -> Iterator[Engine]:
    engine = create_engine(os.environ["SHOP_E2E_DB"])
    yield engine
    engine.dispose()


@pytest.fixture(scope="module")
def rds() -> redis.Redis:
    return redis.Redis.from_url(os.environ["SHOP_E2E_REDIS"], decode_responses=True)


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture
def page(browser, db: Engine, rds: redis.Redis) -> Iterator[Page]:
    seed(db)
    rds.flushdb()
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="zh-CN")
    pg = ctx.new_page()
    resp = pg.request.post(
        f"{URL}/__reset?seed=1&now={T0.isoformat()}", headers={"X-Reset-Token": os.environ["SHOP_E2E_TOKEN"]}
    )
    assert resp.ok
    yield pg
    ctx.close()


def one(db: Engine, table, *where):
    with db.connect() as conn:
        return conn.execute(select(table).where(*where)).mappings().first()


def confirm_modal(page: Page) -> None:
    expect(page.locator("#confirm-modal")).to_be_visible()
    page.get_by_role("button", name="确定").click()


def test_products(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/products")
    page.get_by_role("link", name="下一页").click()
    expect(page.get_by_role("cell", name="SKU-12")).to_be_visible()

    page.get_by_role("link", name="新建商品").click()
    page.get_by_label("SKU").fill("MUG-GREEN")
    page.get_by_label("商品名称").fill("绿色马克杯")
    page.get_by_label("分类").select_option("杯具")
    page.get_by_label("价格（元）").fill("29.90")
    page.get_by_label("库存").fill("50")
    page.get_by_role("button", name="保存").click()
    expect(page.get_by_role("status")).to_have_text("商品已创建")

    page.get_by_placeholder("商品名称或 SKU").fill("绿色")
    page.get_by_role("button", name="查询").click()
    row = page.get_by_role("row", name="MUG-GREEN")
    row.get_by_role("button", name="删除").click()
    page.get_by_role("button", name="取消").click()
    expect(page.locator("#confirm-modal")).to_be_hidden()
    assert one(db, products, products.c.sku == "MUG-GREEN") is not None
    row.get_by_role("button", name="删除").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("商品已删除")
    assert one(db, products, products.c.sku == "MUG-GREEN") is None


def test_ship_and_refund(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/orders")
    page.get_by_label("状态").select_option(label="待发货")
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name="20260311-0001").get_by_role("link", name="查看").click()
    page.get_by_role("button", name="发货").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("订单已标记为发货")
    shipped = one(db, orders, orders.c.order_no == "20260311-0001")
    assert shipped["status"] == "shipped" and shipped["shipped_at"] == T0

    page.get_by_role("link", name="申请退款").click()
    page.get_by_label("退款商品").select_option("MUG-BLUE")
    page.get_by_label("退款数量").fill("1")
    page.get_by_label("质量问题").check()
    page.get_by_label("备注").fill("破损")
    page.get_by_label("我已核对退款信息").check()
    page.get_by_role("button", name="提交退款").click()
    expect(page.get_by_role("status")).to_have_text("退款申请已提交")

    page.goto(f"{URL}/refunds")
    page.get_by_role("row", name="RF202603110001").get_by_role("button", name="同意").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("退款已同意")
    rf = one(db, refunds, refunds.c.refund_no == "RF202603110001")
    assert (rf["order_no"], rf["item_sku"], rf["note"], rf["status"]) == (
        "20260311-0001",
        "MUG-BLUE",
        "破损",
        "approved",
    )


def test_notes(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/orders/20260310-0002")
    page.get_by_label("新增备注").fill("客户要求周末送达")
    page.get_by_role("button", name="添加备注").click()
    expect(page.get_by_role("status")).to_have_text("备注已添加")
    assert one(db, order_notes)["content"] == "客户要求周末送达"
    page.get_by_role("listitem").filter(has_text="客户要求周末送达").get_by_role("button", name="删除").click()
    confirm_modal(page)
    expect(page.get_by_text("暂无备注")).to_be_visible()


def test_settings(page: Page, rds: redis.Redis) -> None:
    page.goto(f"{URL}/settings")
    page.get_by_label("通知邮箱").fill("ops@example.com")
    page.get_by_label("短信通知").uncheck()
    page.get_by_role("button", name="保存设置").click()
    expect(page.get_by_role("status")).to_have_text("设置已保存")
    assert rds.hgetall(SETTINGS_KEY) == {
        "shop_name": "示例小店",
        "notify_email": "ops@example.com",
        "notify_sms": "0",
        "notify_app": "1",
    }


def test_reset_not_reachable_from_browser(page: Page) -> None:
    assert page.request.post(f"{URL}/__reset?seed=9").status == 404
