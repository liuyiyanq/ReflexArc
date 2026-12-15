"""Shared web utilities: template rendering, pagination, and post-redirect flash messages."""

import math
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from fastapi import Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from redis import Redis
from sqlalchemy import Connection, Select, func, select
from sqlalchemy.engine import Engine

from shop_admin.state import AppState

PAGE_SIZE = 10

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")

ORDER_STATUS = {"paid": "To Ship", "shipped": "Shipped", "completed": "Completed", "cancelled": "Cancelled"}
REFUND_STATUS = {"pending": "Pending", "approved": "Approved", "rejected": "Rejected"}
PRODUCT_STATUS = {"on": "Listed", "off": "Unlisted"}
REFUND_REASONS = ["Quality Issue", "Wrong Item", "Missing Item", "No Longer Needed", "Other"]

# Redirects after a successful submission pass only a message code; the page displays the matching text.
MESSAGES = {
    "product_created": "Product created",
    "product_updated": "Product saved",
    "product_deleted": "Product deleted",
    "order_shipped": "Order marked as shipped",
    "order_cancelled": "Order cancelled",
    "note_added": "Note added",
    "note_deleted": "Note deleted",
    "refund_created": "Refund request submitted",
    "refund_approved": "Refund approved",
    "refund_rejected": "Refund rejected",
    "settings_saved": "Settings saved",
    "shipping_saved": "Shipping settings saved",
}

templates.env.globals.update(
    ORDER_STATUS=ORDER_STATUS, REFUND_STATUS=REFUND_STATUS, PRODUCT_STATUS=PRODUCT_STATUS, MESSAGES=MESSAGES
)
templates.env.filters["money"] = lambda v: f"{Decimal(v):,.2f}"
templates.env.filters["dt"] = lambda v: v.strftime("%Y-%m-%d %H:%M") if v else ""


def engine(request: Request) -> Engine:
    return request.app.state.engine


def redis_client(request: Request) -> Redis:
    return request.app.state.redis


def app_state(request: Request) -> AppState:
    return request.app.state.shop


def render(request: Request, template: str, status_code: int = 200, **ctx: Any) -> HTMLResponse:
    ctx.setdefault("msg", MESSAGES.get(request.query_params.get("msg", "")))
    return templates.TemplateResponse(request, template, ctx, status_code=status_code)


def redirect(path: str, msg: str | None = None) -> RedirectResponse:
    url = f"{path}?{urlencode({'msg': msg})}" if msg else path
    return RedirectResponse(url, status_code=303)


@dataclass
class Page:
    rows: list[Any]
    page: int
    pages: int
    total: int

    def link(self, request: Request, page: int) -> str:
        params = {k: v for k, v in request.query_params.items() if k not in ("page", "msg")}
        params["page"] = str(page)
        return f"{request.url.path}?{urlencode(params)}"


def paginate(conn: Connection, stmt: Select, page: int) -> Page:
    total = conn.execute(select(func.count()).select_from(stmt.order_by(None).subquery())).scalar_one()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(1, page), pages)
    rows = conn.execute(stmt.limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)).mappings().all()
    return Page(rows=list(rows), page=page, pages=pages, total=total)
