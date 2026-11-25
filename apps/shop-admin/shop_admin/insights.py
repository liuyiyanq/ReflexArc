"""销量统计（Canvas 柱状图 + 当天订单明细表）和物流设置（封闭 Shadow DOM 控件）。"""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, select

from shop_admin.schema import orders
from shop_admin.web import ORDER_STATUS, app_state, engine, redirect, redis_client, render

router = APIRouter()

SHIPPING_KEY = "shop:shipping"
CARRIERS = ["顺丰速运", "中通快递", "圆通速递", "京东物流"]
THRESHOLDS = ["不包邮", "满 99 元", "满 199 元", "满 299 元"]
SWITCHES = {"auto_refund": "小额退款自动同意", "auto_offshelf": "缺货自动下架"}
DEFAULT_SHIPPING = {"carrier": "中通快递", "free_threshold": "满 99 元", "auto_refund": "off", "auto_offshelf": "on"}
DAYS = 14


def load_shipping(request: Request) -> dict[str, str]:
    return DEFAULT_SHIPPING | redis_client(request).hgetall(SHIPPING_KEY)


@router.get("/sales")
def sales(request: Request):
    end = app_state(request).now().date()
    start = end - timedelta(days=DAYS - 1)
    day = func.date(orders.c.created_at)
    with engine(request).connect() as conn:
        counts = dict(
            conn.execute(
                select(day, func.count())
                .where(orders.c.created_at >= datetime.combine(start, datetime.min.time()))
                .group_by(day)
            ).all()
        )
    counts = {str(k): v for k, v in counts.items()}
    series = [
        {"day": d.isoformat(), "n": counts.get(d.isoformat(), 0)} for d in (start + timedelta(i) for i in range(DAYS))
    ]
    return render(request, "sales.html", series=series)


@router.get("/sales/{day}")
def sales_day(request: Request, day: str):
    try:
        d = date.fromisoformat(day)
    except ValueError as e:
        raise HTTPException(404, "日期不合法") from e
    lo = datetime.combine(d, datetime.min.time())
    with engine(request).connect() as conn:
        rows = (
            conn.execute(
                select(orders)
                .where(orders.c.created_at >= lo, orders.c.created_at < lo + timedelta(days=1))
                .order_by(orders.c.order_no)
            )
            .mappings()
            .all()
        )
    by_status = {s: sum(r["status"] == s for r in rows) for s in ORDER_STATUS}
    return render(request, "sales_day.html", day=d, rows=rows, by_status=by_status)


@router.get("/shipping")
def shipping_page(request: Request):
    return render(
        request, "shipping.html", s=load_shipping(request), carriers=CARRIERS, thresholds=THRESHOLDS, switches=SWITCHES
    )


@router.post("/shipping")
async def save_shipping(request: Request):
    form = await request.form()
    values = {"carrier": str(form.get("carrier", "")), "free_threshold": str(form.get("free_threshold", ""))}
    if values["carrier"] not in CARRIERS or values["free_threshold"] not in THRESHOLDS:
        raise HTTPException(400, "物流设置不合法")
    for k in SWITCHES:
        values[k] = "on" if form.get(k) == "on" else "off"
    redis_client(request).hset(SHIPPING_KEY, mapping=values)
    return redirect("/shipping", "shipping_saved")
