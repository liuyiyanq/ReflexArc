"""Golden solution scripts for shop-admin tasks: prove each task is solvable through the UI.

Each function receives a Playwright Page already opened at start_url and the app base URL;
information-retrieval tasks return the answer string. Invoked by scripts/run_golden.py via envd.
"""

from collections.abc import Callable

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}


def golden(task_id: str) -> Callable[[Golden], Golden]:
    def register(fn: Golden) -> Golden:
        GOLDEN[task_id] = fn
        return fn

    return register


def toast(page: Page, text: str) -> None:
    expect(page.get_by_role("status")).to_have_text(text)


def confirm(page: Page) -> None:
    page.locator("#confirm-modal").get_by_role("button", name="Confirm").click()


def open_order(page: Page, base: str, order_no: str) -> None:
    page.goto(f"{base}/orders")
    page.get_by_placeholder("Order no. or customer name").fill(order_no)
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name=order_no).get_by_role("link", name="View").click()


def ship(page: Page) -> None:
    page.get_by_role("button", name="Ship").click()
    confirm(page)
    toast(page, "Order marked as shipped")


def add_note(page: Page, text: str) -> None:
    page.get_by_label("New Note").fill(text)
    page.get_by_role("button", name="Add Note").click()
    toast(page, "Note added")


def refund(page: Page, base: str, order_no: str, sku: str, qty: int, reason: str, note: str = "") -> None:
    open_order(page, base, order_no)
    page.get_by_role("link", name="Request Refund").click()
    page.get_by_label("Refund Item").select_option(sku)
    page.get_by_label("Refund Quantity").fill(str(qty))
    page.get_by_label(reason).check()
    if note:
        page.get_by_label("Note").fill(note)
    page.get_by_label("I have verified the refund details").check()
    page.get_by_role("button", name="Submit Refund").click()
    toast(page, "Refund request submitted")


def review_refund(page: Page, base: str, refund_no: str, action: str) -> None:
    page.goto(f"{base}/refunds")
    page.get_by_placeholder("Refund no. or order no.").fill(refund_no)
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name=refund_no).get_by_role("button", name=action).click()
    confirm(page)
    toast(page, "Refund approved" if action == "Approve" else "Refund rejected")


def edit_product(page: Page, base: str, keyword: str, **fields: str) -> None:
    page.goto(f"{base}/products")
    page.get_by_placeholder("Product name or SKU").fill(keyword)
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name=keyword).get_by_role("link", name="Edit").click()
    labels = {"name": "Product Name", "price": "Price (CNY)", "stock": "Stock"}
    for key, value in fields.items():
        if key == "status":
            page.get_by_label(value, exact=True).check()
        else:
            page.get_by_label(labels[key]).fill(value)
    page.get_by_role("button", name="Save").click()
    toast(page, "Product saved")


def create_product(page: Page, base: str, sku: str, name: str, category: str, price: str, stock: str, status: str):
    page.goto(f"{base}/products")
    page.get_by_role("link", name="New Product").click()
    page.get_by_label("SKU").fill(sku)
    page.get_by_label("Product Name").fill(name)
    page.get_by_label("Category").select_option(category)
    page.get_by_label("Price (CNY)").fill(price)
    page.get_by_label("Stock").fill(stock)
    page.get_by_label(status, exact=True).check()
    page.get_by_role("button", name="Save").click()
    toast(page, "Product created")


@golden("shop.order.ship_by_no_001")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260308-0001")
    ship(page)


@golden("shop.order.ship_by_customer_002")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/orders")
    page.get_by_placeholder("Order no. or customer name").fill("Ryan Adams")
    page.get_by_label("Status").select_option(label="To Ship")
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name="Ryan Adams").get_by_role("link", name="View").click()
    ship(page)


@golden("shop.order.ship_oldest_003")
def _(page: Page, base: str) -> None:
    page.get_by_label("Status").select_option(label="To Ship")
    page.get_by_role("button", name="Search").click()
    # Orders are sorted newest-first, so the oldest order is the last row on the last page.
    while page.get_by_role("link", name="Next").count():
        page.get_by_role("link", name="Next").click()
    page.locator("tbody tr").last.get_by_role("link", name="View").click()
    ship(page)


@golden("shop.order.cancel_004")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260310-0005")
    page.get_by_role("button", name="Cancel Order").click()
    confirm(page)
    toast(page, "Order cancelled")


@golden("shop.order.cancel_with_note_005")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260309-0004")
    page.get_by_role("button", name="Cancel Order").click()
    confirm(page)
    toast(page, "Order cancelled")
    add_note(page, "Customer requested cancellation")


@golden("shop.order.note_add_006")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260306-0009")
    add_note(page, "Replacement gift sent")


@golden("shop.order.note_delete_007")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260307-0004")
    page.get_by_role("listitem").filter(has_text="Customer called to follow up").get_by_role(
        "button", name="Delete"
    ).click()
    confirm(page)
    toast(page, "Note deleted")


@golden("shop.order.ship_and_note_008")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260311-0007")
    ship(page)
    add_note(page, "SF Express tracking SF1234567890")


@golden("shop.order.ship_two_009")
def _(page: Page, base: str) -> None:
    for customer in ("Caleb Baker", "Owen Allen"):
        page.goto(f"{base}/orders")
        page.get_by_placeholder("Order no. or customer name").fill(customer)
        page.get_by_label("Status").select_option(label="To Ship")
        page.get_by_role("button", name="Search").click()
        page.get_by_role("row", name=customer).get_by_role("link", name="View").click()
        ship(page)


@golden("shop.refund.create_basic_010")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260307-0001", "BOX-BLACK", 1, "Quality Issue", "Cracked lid")


@golden("shop.refund.partial_qty_011")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260306-0005", "PAN-RED", 2, "Wrong Item")


@golden("shop.refund.distractor_012")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260305-0004", "PAN-GREEN", 1, "Missing Item", "Only received one pan")


@golden("shop.refund.approve_013")
def _(page: Page, base: str) -> None:
    review_refund(page, base, "RF202603090039", "Approve")


@golden("shop.refund.reject_014")
def _(page: Page, base: str) -> None:
    review_refund(page, base, "20260308-0002", "Reject")


@golden("shop.refund.approve_all_pending_015")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/refunds?status=pending")
    while page.get_by_role("button", name="Approve").count():
        page.get_by_role("button", name="Approve").first.click()
        confirm(page)
        toast(page, "Refund approved")
        page.goto(f"{base}/refunds?status=pending")


@golden("shop.refund.create_then_approve_016")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260306-0008", "RACK-GRAY", 1, "Quality Issue")
    review_refund(page, base, "20260306-0008", "Approve")


@golden("shop.refund.highest_price_017")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260310-0003", "BOARD-GREEN", 1, "No Longer Needed")


@golden("shop.product.create_018")
def _(page: Page, base: str) -> None:
    create_product(page, base, "MUG-WHITE", "White Mug", "Drinkware", "26.90", "50", "Listed")


@golden("shop.product.create_offline_019")
def _(page: Page, base: str) -> None:
    create_product(page, base, "TOWEL-PINK", "Pink Towel", "Home Textiles", "23.50", "0", "Unlisted")


@golden("shop.product.price_020")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "Gray Thermos", price="89")


@golden("shop.product.stock_021")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "Green Soup Pot", stock="40")


@golden("shop.product.offline_zero_stock_022")
def _(page: Page, base: str) -> None:
    targets = []
    page.goto(f"{base}/products?status=on")
    while True:
        for row in page.locator("tbody tr").all():
            cells = row.locator("td").all_inner_texts()
            if len(cells) > 4 and cells[4] == "0":
                targets.append(cells[0])
        if not page.get_by_role("link", name="Next").count():
            break
        page.get_by_role("link", name="Next").click()
    for sku in targets:
        edit_product(page, base, sku, status="Unlisted")


@golden("shop.product.online_023")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "Blue Ceramic Bowl", status="Listed")


@golden("shop.product.delete_024")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/products")
    page.get_by_placeholder("Product name or SKU").fill("Pink Storage Box")
    page.get_by_role("button", name="Search").click()
    page.get_by_role("row", name="Pink Storage Box").get_by_role("button", name="Delete").click()
    confirm(page)
    toast(page, "Product deleted")


@golden("shop.product.rename_025")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "GLASS-PINK", name="Pink Water Glass", price="13.90")


@golden("shop.settings.notify_026")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.get_by_label("Notification Email").fill("ops@yuejia.example.com")
    page.get_by_label("SMS Notifications").uncheck()
    page.get_by_role("button", name="Save Settings").click()
    toast(page, "Settings saved")


@golden("shop.settings.rename_027")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.get_by_label("Shop Name").fill("Yuejia Home Official Store")
    page.get_by_role("button", name="Save Settings").click()
    toast(page, "Settings saved")


@golden("shop.info.address_028")
def _(page: Page, base: str) -> str:
    open_order(page, base, "20260306-0002")
    address = page.locator("dt", has_text="Shipping Address").locator("xpath=following-sibling::dd[1]").inner_text()
    return address.rsplit(", ", 1)[-1]


@golden("shop.info.pending_refunds_029")
def _(page: Page, base: str) -> str:
    return page.locator(".card", has_text="Pending Refunds").locator(".num").inner_text()


@golden("shop.info.stock_030")
def _(page: Page, base: str) -> str:
    page.goto(f"{base}/products")
    page.get_by_placeholder("Product name or SKU").fill("Gray Mug")
    page.get_by_role("button", name="Search").click()
    cells = page.get_by_role("row", name="Gray Mug").locator("td").all_inner_texts()
    return f"{cells[4]} left in stock"
