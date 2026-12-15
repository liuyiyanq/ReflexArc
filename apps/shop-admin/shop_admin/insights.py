"""Sales analytics (Canvas bar chart + daily order breakdown) and shipping settings (closed Shadow DOM controls)."""

from datetime import date, datetime, timedelta

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func, select

from shop_admin.schema import orders
from shop_admin.web import ORDER_STATUS, app_state, engine, redirect, redis_client, render

router = APIRouter()

SHIPPING_KEY = "shop:shipping"
CARRIERS = ["SF Express", "ZTO Express", "YTO Express", "JD Logistics"]
THRESHOLDS = ["No Free Shipping", "Over 99 CNY", "Over 199 CNY", "Over 299 CNY"]
SWITCHES = {"auto_refund": "Auto-approve small refunds", "auto_offshelf": "Auto-unlist out-of-stock"}
DEFAULT_SHIPPING = {
    "carrier": "ZTO Express",
    "free_threshold": "Over 99 CNY",
    "auto_refund": "off",
    "auto_offshelf": "on",
}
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
        raise HTTPException(404, "Invalid date") from e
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
        raise HTTPException(400, "Invalid shipping settings")
    for k in SWITCHES:
        values[k] = "on" if form.get(k) == "on" else "off"
    redis_client(request).hset(SHIPPING_KEY, mapping=values)
    return redirect("/shipping", "shipping_saved")
