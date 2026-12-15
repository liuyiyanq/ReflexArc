"""Orders: list, detail, ship, cancel, notes, and refund requests."""

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Form, HTTPException, Request
from sqlalchemy import Connection, delete, func, insert, select, update

from shop_admin.schema import order_items, order_notes, orders, refunds
from shop_admin.web import ORDER_STATUS, REFUND_REASONS, app_state, engine, paginate, redirect, render

router = APIRouter()


@router.get("/orders")
def list_orders(request: Request, q: str = "", status: str = "", date_from: str = "", date_to: str = "", page: int = 1):
    stmt = select(orders).order_by(orders.c.created_at.desc(), orders.c.order_no.desc())
    if q:
        stmt = stmt.where(orders.c.order_no.contains(q) | orders.c.customer.contains(q))
    if status in ORDER_STATUS:
        stmt = stmt.where(orders.c.status == status)
    if d := parse_date(date_from):
        stmt = stmt.where(orders.c.created_at >= datetime.combine(d, time.min))
    if d := parse_date(date_to):
        stmt = stmt.where(orders.c.created_at < datetime.combine(d + timedelta(days=1), time.min))
    with engine(request).connect() as conn:
        result = paginate(conn, stmt, page)
    filters = {"q": q, "status": status, "date_from": date_from, "date_to": date_to}
    return render(request, "orders.html", result=result, filters=filters)


@router.get("/orders/{order_no}")
def order_detail(request: Request, order_no: str):
    with engine(request).connect() as conn:
        order = get_order(conn, order_no)
        items = conn.execute(select(order_items).where(order_items.c.order_no == order_no)).mappings().all()
        notes = (
            conn.execute(select(order_notes).where(order_notes.c.order_no == order_no).order_by(order_notes.c.id))
            .mappings()
            .all()
        )
        order_refunds = (
            conn.execute(select(refunds).where(refunds.c.order_no == order_no).order_by(refunds.c.id)).mappings().all()
        )
    return render(request, "order_detail.html", order=order, items=items, notes=notes, refunds=order_refunds)


@router.post("/orders/{order_no}/ship")
def ship_order(request: Request, order_no: str):
    return change_status(request, order_no, "shipped", "order_shipped")


@router.post("/orders/{order_no}/cancel")
def cancel_order(request: Request, order_no: str):
    return change_status(request, order_no, "cancelled", "order_cancelled")


@router.post("/orders/{order_no}/notes")
def add_note(request: Request, order_no: str, content: str = Form("")):
    content = content.strip()
    with engine(request).begin() as conn:
        get_order(conn, order_no)
        if content:
            conn.execute(insert(order_notes).values(order_no=order_no, content=content, created_at=now(request)))
    return redirect(f"/orders/{order_no}", "note_added" if content else None)


@router.post("/orders/{order_no}/notes/{note_id}/delete")
def delete_note(request: Request, order_no: str, note_id: int):
    with engine(request).begin() as conn:
        conn.execute(delete(order_notes).where((order_notes.c.id == note_id) & (order_notes.c.order_no == order_no)))
    return redirect(f"/orders/{order_no}", "note_deleted")


@router.get("/orders/{order_no}/refund")
def refund_form(request: Request, order_no: str):
    with engine(request).connect() as conn:
        order = get_order(conn, order_no)
        items = refundable_items(conn, order_no)
    return render(request, "refund_form.html", order=order, items=items, reasons=REFUND_REASONS, form={}, errors={})


@router.post("/orders/{order_no}/refund")
def create_refund(
    request: Request,
    order_no: str,
    item_sku: str = Form(""),
    qty: str = Form(""),
    reason: str = Form(""),
    note: str = Form(""),
    confirm: str = Form(""),
):
    form = {"item_sku": item_sku, "qty": qty, "reason": reason, "note": note.strip(), "confirm": confirm}
    with engine(request).begin() as conn:
        order = get_order(conn, order_no)
        items = refundable_items(conn, order_no)
        errors: dict[str, str] = {}
        item = next((i for i in items if i["sku"] == item_sku), None)
        if order["status"] == "cancelled":
            errors["order"] = "Cancelled orders cannot be refunded"
        if item is None:
            errors["item_sku"] = "Please select a product to refund"
        try:
            n = int(qty)
            if n < 1 or (item is not None and n > item["refundable"]):
                raise ValueError
        except ValueError:
            errors["qty"] = (
                f"Refund quantity must be between 1 and {item['refundable'] if item else 'refundable quantity'}"
            )
            n = 0
        if reason not in REFUND_REASONS:
            errors["reason"] = "Please select a refund reason"
        if not confirm:
            errors["confirm"] = "Please check the confirmation box"
        if errors:
            return render(
                request,
                "refund_form.html",
                400,
                order=order,
                items=items,
                reasons=REFUND_REASONS,
                form=form,
                errors=errors,
            )
        seq = conn.execute(select(func.count()).select_from(refunds)).scalar_one() + 1
        conn.execute(
            insert(refunds).values(
                refund_no=f"RF{now(request):%Y%m%d}{seq:04d}",
                order_no=order_no,
                item_sku=item_sku,
                qty=n,
                amount=item["unit_price"] * n,
                reason=reason,
                note=form["note"],
                status="pending",
                created_at=now(request),
            )
        )
    app_state(request).cache.clear()
    return redirect(f"/orders/{order_no}", "refund_created")


def change_status(request: Request, order_no: str, target: str, msg: str):
    with engine(request).begin() as conn:
        order = get_order(conn, order_no)
        if order["status"] != "paid":
            raise HTTPException(409, f'Order status is "{ORDER_STATUS[order["status"]]}"; this action is not allowed')
        values = {"status": target}
        if target == "shipped":
            values["shipped_at"] = now(request)
        conn.execute(update(orders).where(orders.c.order_no == order_no).values(**values))
    app_state(request).cache.clear()
    return redirect(f"/orders/{order_no}", msg)


def get_order(conn: Connection, order_no: str):
    order = conn.execute(select(orders).where(orders.c.order_no == order_no)).mappings().first()
    if order is None:
        raise HTTPException(404, "Order not found")
    return order


def refundable_items(conn: Connection, order_no: str) -> list[dict]:
    """Refundable quantity per order item = purchased quantity - non-rejected refunded quantity."""
    refunded = dict(
        conn.execute(
            select(refunds.c.item_sku, func.sum(refunds.c.qty))
            .where((refunds.c.order_no == order_no) & (refunds.c.status != "rejected"))
            .group_by(refunds.c.item_sku)
        ).all()
    )
    items = conn.execute(select(order_items).where(order_items.c.order_no == order_no)).mappings().all()
    return [dict(i, refundable=i["qty"] - int(refunded.get(i["sku"], 0))) for i in items]


def parse_date(s: str) -> date | None:
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def now(request: Request) -> datetime:
    return app_state(request).now()
