"""Refunds: list, filter, and review."""

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import select, update

from shop_admin.schema import refunds
from shop_admin.web import REFUND_STATUS, app_state, engine, paginate, redirect, render

router = APIRouter()


@router.get("/refunds")
def list_refunds(request: Request, q: str = "", status: str = "", page: int = 1):
    stmt = select(refunds).order_by(refunds.c.id.desc())
    if q:
        stmt = stmt.where(refunds.c.refund_no.contains(q) | refunds.c.order_no.contains(q))
    if status in REFUND_STATUS:
        stmt = stmt.where(refunds.c.status == status)
    with engine(request).connect() as conn:
        result = paginate(conn, stmt, page)
    return render(request, "refunds.html", result=result, q=q, status=status)


@router.post("/refunds/{refund_no}/approve")
def approve(request: Request, refund_no: str):
    return review(request, refund_no, "approved", "refund_approved")


@router.post("/refunds/{refund_no}/reject")
def reject(request: Request, refund_no: str):
    return review(request, refund_no, "rejected", "refund_rejected")


def review(request: Request, refund_no: str, target: str, msg: str):
    with engine(request).begin() as conn:
        status = conn.execute(select(refunds.c.status).where(refunds.c.refund_no == refund_no)).scalar_one_or_none()
        if status is None:
            raise HTTPException(404, "Refund not found")
        if status != "pending":
            raise HTTPException(409, f'Refund is already "{REFUND_STATUS[status]}"')
        conn.execute(
            update(refunds)
            .where(refunds.c.refund_no == refund_no)
            .values(status=target, reviewed_at=app_state(request).now())
        )
    app_state(request).cache.clear()
    return redirect("/refunds", msg)
