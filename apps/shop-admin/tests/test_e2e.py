"""End-to-end tests: drive containerized shop-admin with Playwright and verify state in MySQL and Redis.

Started by scripts/e2e.sh with environment variables set; skipped when SHOP_E2E_URL is unset.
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
pytestmark = pytest.mark.skipif(not URL, reason="Requires environment started by scripts/e2e.sh")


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
    ctx = browser.new_context(viewport={"width": 1280, "height": 800}, locale="en-US")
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
    page.get_by_role("button", name="Confirm").click()


def test_products(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/products")
    page.get_by_role("link", name="Next").click()
    expect(page.get_by_role("cell", name="SKU-12")).to_be_visible()

    page.get_by_role("link", name="New Product").click()
    page.get_by_label("SKU").fill("MUG-GREEN")
    page.get_by_label("Product Name").fill("Green Mug")
    page.get_by_label("Category").select_option("Drinkware")
    page.get_by_label("Price (CNY)").fill("29.90")
    page.get_by_label("Stock").fill("50")
    page.get_by_role("button", name="Save").click()
    expect(page.get_by_role("status")).to_have_text("Product created")

    page.get_by_placeholder("Product name or SKU").fill("Green")
    page.get_by_role("button", name="Search").click()
    row = page.get_by_role("row", name="MUG-GREEN")
    row.get_by_role("button", name="Delete").click()
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("#confirm-modal")).to_be_hidden()
    assert one(db, products, products.c.sku == "MUG-GREEN") is not None
    row.get_by_role("button", name="Delete").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("Product deleted")
    assert one(db, products, products.c.sku == "MUG-GREEN") is None


def test_ship_and_refund(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/orders")
    page.get_by_label("Status").select_option(label="To Ship")
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name="20260311-0001").get_by_role("link", name="View").click()
    page.get_by_role("button", name="Ship").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("Order marked as shipped")
    shipped = one(db, orders, orders.c.order_no == "20260311-0001")
    assert shipped["status"] == "shipped" and shipped["shipped_at"] == T0

    page.get_by_role("link", name="Request Refund").click()
    page.get_by_label("Refund Item").select_option("MUG-BLUE")
    page.get_by_label("Refund Quantity").fill("1")
    page.get_by_label("Quality Issue").check()
    page.get_by_label("Note").fill("Damaged")
    page.get_by_label("I have verified the refund details").check()
    page.get_by_role("button", name="Submit Refund").click()
    expect(page.get_by_role("status")).to_have_text("Refund request submitted")

    page.goto(f"{URL}/refunds")
    page.get_by_role("row", name="RF202603110001").get_by_role("button", name="Approve").click()
    confirm_modal(page)
    expect(page.get_by_role("status")).to_have_text("Refund approved")
    rf = one(db, refunds, refunds.c.refund_no == "RF202603110001")
    assert (rf["order_no"], rf["item_sku"], rf["note"], rf["status"]) == (
        "20260311-0001",
        "MUG-BLUE",
        "Damaged",
        "approved",
    )


def test_notes(page: Page, db: Engine) -> None:
    page.goto(f"{URL}/orders/20260310-0002")
    page.get_by_label("New Note").fill("Customer requested weekend delivery")
    page.get_by_role("button", name="Add Note").click()
    expect(page.get_by_role("status")).to_have_text("Note added")
    assert one(db, order_notes)["content"] == "Customer requested weekend delivery"
    page.get_by_role("listitem").filter(has_text="Customer requested weekend delivery").get_by_role(
        "button", name="Delete"
    ).click()
    confirm_modal(page)
    expect(page.get_by_text("No notes")).to_be_visible()


def test_settings(page: Page, rds: redis.Redis) -> None:
    page.goto(f"{URL}/settings")
    page.get_by_label("Notification Email").fill("ops@example.com")
    page.get_by_label("SMS Notifications").uncheck()
    page.get_by_role("button", name="Save Settings").click()
    expect(page.get_by_role("status")).to_have_text("Settings saved")
    assert rds.hgetall(SETTINGS_KEY) == {
        "shop_name": "Demo Shop",
        "notify_email": "ops@example.com",
        "notify_sms": "0",
        "notify_app": "1",
    }


def test_reset_not_reachable_from_browser(page: Page) -> None:
    assert page.request.post(f"{URL}/__reset?seed=9").status == 404
