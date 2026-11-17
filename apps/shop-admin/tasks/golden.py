"""shop-admin 各任务的标准答案脚本：证明任务能在界面上完成。

每个函数接收已经打开起始页的 Playwright Page 和 App 根地址，信息检索类任务返回答案字符串。
由 scripts/run_golden.py 通过 envd 调用。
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
    page.locator("#confirm-modal").get_by_role("button", name="确定").click()


def open_order(page: Page, base: str, order_no: str) -> None:
    page.goto(f"{base}/orders")
    page.get_by_placeholder("订单号或客户姓名").fill(order_no)
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name=order_no).get_by_role("link", name="查看").click()


def ship(page: Page) -> None:
    page.get_by_role("button", name="发货").click()
    confirm(page)
    toast(page, "订单已标记为发货")


def add_note(page: Page, text: str) -> None:
    page.get_by_label("新增备注").fill(text)
    page.get_by_role("button", name="添加备注").click()
    toast(page, "备注已添加")


def refund(page: Page, base: str, order_no: str, sku: str, qty: int, reason: str, note: str = "") -> None:
    open_order(page, base, order_no)
    page.get_by_role("link", name="申请退款").click()
    page.get_by_label("退款商品").select_option(sku)
    page.get_by_label("退款数量").fill(str(qty))
    page.get_by_label(reason).check()
    if note:
        page.get_by_label("备注").fill(note)
    page.get_by_label("我已核对退款信息").check()
    page.get_by_role("button", name="提交退款").click()
    toast(page, "退款申请已提交")


def review_refund(page: Page, base: str, refund_no: str, action: str) -> None:
    page.goto(f"{base}/refunds")
    page.get_by_placeholder("退款单号或订单号").fill(refund_no)
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name=refund_no).get_by_role("button", name=action).click()
    confirm(page)
    toast(page, "退款已同意" if action == "同意" else "退款已拒绝")


def edit_product(page: Page, base: str, keyword: str, **fields: str) -> None:
    page.goto(f"{base}/products")
    page.get_by_placeholder("商品名称或 SKU").fill(keyword)
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name=keyword).get_by_role("link", name="编辑").click()
    labels = {"name": "商品名称", "price": "价格（元）", "stock": "库存"}
    for key, value in fields.items():
        if key == "status":
            page.get_by_label(value, exact=True).check()
        else:
            page.get_by_label(labels[key]).fill(value)
    page.get_by_role("button", name="保存").click()
    toast(page, "商品已保存")


def create_product(page: Page, base: str, sku: str, name: str, category: str, price: str, stock: str, status: str):
    page.goto(f"{base}/products")
    page.get_by_role("link", name="新建商品").click()
    page.get_by_label("SKU").fill(sku)
    page.get_by_label("商品名称").fill(name)
    page.get_by_label("分类").select_option(category)
    page.get_by_label("价格（元）").fill(price)
    page.get_by_label("库存").fill(stock)
    page.get_by_label(status, exact=True).check()
    page.get_by_role("button", name="保存").click()
    toast(page, "商品已创建")


@golden("shop.order.ship_by_no_001")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260308-0001")
    ship(page)


@golden("shop.order.ship_by_customer_002")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/orders")
    page.get_by_placeholder("订单号或客户姓名").fill("何超")
    page.get_by_label("状态").select_option(label="待发货")
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name="何超").get_by_role("link", name="查看").click()
    ship(page)


@golden("shop.order.ship_oldest_003")
def _(page: Page, base: str) -> None:
    page.get_by_label("状态").select_option(label="待发货")
    page.get_by_role("button", name="查询").click()
    # 列表按下单时间倒序，最早的在最后一页最后一行
    while page.get_by_role("link", name="下一页").count():
        page.get_by_role("link", name="下一页").click()
    page.locator("tbody tr").last.get_by_role("link", name="查看").click()
    ship(page)


@golden("shop.order.cancel_004")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260310-0005")
    page.get_by_role("button", name="取消订单").click()
    confirm(page)
    toast(page, "订单已取消")


@golden("shop.order.cancel_with_note_005")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260309-0004")
    page.get_by_role("button", name="取消订单").click()
    confirm(page)
    toast(page, "订单已取消")
    add_note(page, "客户申请取消")


@golden("shop.order.note_add_006")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260306-0009")
    add_note(page, "已补发赠品")


@golden("shop.order.note_delete_007")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260307-0004")
    page.get_by_role("listitem").filter(has_text="客户来电催单").get_by_role("button", name="删除").click()
    confirm(page)
    toast(page, "备注已删除")


@golden("shop.order.ship_and_note_008")
def _(page: Page, base: str) -> None:
    open_order(page, base, "20260311-0007")
    ship(page)
    add_note(page, "顺丰单号 SF1234567890")


@golden("shop.order.ship_two_009")
def _(page: Page, base: str) -> None:
    for customer in ("林军", "孙涛"):
        page.goto(f"{base}/orders")
        page.get_by_placeholder("订单号或客户姓名").fill(customer)
        page.get_by_label("状态").select_option(label="待发货")
        page.get_by_role("button", name="查询").click()
        page.get_by_role("row", name=customer).get_by_role("link", name="查看").click()
        ship(page)


@golden("shop.refund.create_basic_010")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260307-0001", "BOX-BLACK", 1, "质量问题", "盒盖开裂")


@golden("shop.refund.partial_qty_011")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260306-0005", "PAN-RED", 2, "发错货")


@golden("shop.refund.distractor_012")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260305-0004", "PAN-GREEN", 1, "少件漏发", "只收到一口锅")


@golden("shop.refund.approve_013")
def _(page: Page, base: str) -> None:
    review_refund(page, base, "RF202603090039", "同意")


@golden("shop.refund.reject_014")
def _(page: Page, base: str) -> None:
    review_refund(page, base, "20260308-0002", "拒绝")


@golden("shop.refund.approve_all_pending_015")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/refunds?status=pending")
    while page.get_by_role("button", name="同意").count():
        page.get_by_role("button", name="同意").first.click()
        confirm(page)
        toast(page, "退款已同意")
        page.goto(f"{base}/refunds?status=pending")


@golden("shop.refund.create_then_approve_016")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260306-0008", "RACK-GRAY", 1, "质量问题")
    review_refund(page, base, "20260306-0008", "同意")


@golden("shop.refund.highest_price_017")
def _(page: Page, base: str) -> None:
    refund(page, base, "20260310-0003", "BOARD-GREEN", 1, "不想要了")


@golden("shop.product.create_018")
def _(page: Page, base: str) -> None:
    create_product(page, base, "MUG-WHITE", "白色马克杯", "杯具", "26.90", "50", "上架")


@golden("shop.product.create_offline_019")
def _(page: Page, base: str) -> None:
    create_product(page, base, "TOWEL-PINK", "粉色毛巾", "家纺", "23.50", "0", "下架")


@golden("shop.product.price_020")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "灰色保温杯", price="89")


@golden("shop.product.stock_021")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "绿色汤锅", stock="40")


@golden("shop.product.offline_zero_stock_022")
def _(page: Page, base: str) -> None:
    targets = []
    page.goto(f"{base}/products?status=on")
    while True:
        for row in page.locator("tbody tr").all():
            cells = row.locator("td").all_inner_texts()
            if len(cells) > 4 and cells[4] == "0":
                targets.append(cells[0])
        if not page.get_by_role("link", name="下一页").count():
            break
        page.get_by_role("link", name="下一页").click()
    for sku in targets:
        edit_product(page, base, sku, status="下架")


@golden("shop.product.online_023")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "蓝色陶瓷碗", status="上架")


@golden("shop.product.delete_024")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/products")
    page.get_by_placeholder("商品名称或 SKU").fill("粉色收纳盒")
    page.get_by_role("button", name="查询").click()
    page.get_by_role("row", name="粉色收纳盒").get_by_role("button", name="删除").click()
    confirm(page)
    toast(page, "商品已删除")


@golden("shop.product.rename_025")
def _(page: Page, base: str) -> None:
    edit_product(page, base, "GLASS-PINK", name="粉色玻璃水杯", price="13.90")


@golden("shop.settings.notify_026")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.get_by_label("通知邮箱").fill("ops@yuejia.example.com")
    page.get_by_label("短信通知").uncheck()
    page.get_by_role("button", name="保存设置").click()
    toast(page, "设置已保存")


@golden("shop.settings.rename_027")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/settings")
    page.get_by_label("店铺名称").fill("悦家生活官方店")
    page.get_by_role("button", name="保存设置").click()
    toast(page, "设置已保存")


@golden("shop.info.address_028")
def _(page: Page, base: str) -> str:
    open_order(page, base, "20260306-0002")
    address = page.locator("dt", has_text="收货地址").locator("xpath=following-sibling::dd[1]").inner_text()
    return address[:3]


@golden("shop.info.pending_refunds_029")
def _(page: Page, base: str) -> str:
    return page.locator(".card", has_text="待审核退款").locator(".num").inner_text()


@golden("shop.info.stock_030")
def _(page: Page, base: str) -> str:
    page.goto(f"{base}/products")
    page.get_by_placeholder("商品名称或 SKU").fill("灰色马克杯")
    page.get_by_role("button", name="查询").click()
    cells = page.get_by_role("row", name="灰色马克杯").locator("td").all_inner_texts()
    return f"还剩 {cells[4]} 件"
