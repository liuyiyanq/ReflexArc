"""页面公共部分：模板渲染、分页、提交后重定向的提示信息。"""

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

ORDER_STATUS = {"paid": "待发货", "shipped": "已发货", "completed": "已完成", "cancelled": "已取消"}
REFUND_STATUS = {"pending": "待审核", "approved": "已同意", "rejected": "已拒绝"}
PRODUCT_STATUS = {"on": "上架", "off": "下架"}
REFUND_REASONS = ["质量问题", "发错货", "少件漏发", "不想要了", "其他"]

# 提交成功后重定向时只带一个消息码，页面上显示对应的中文提示
MESSAGES = {
    "product_created": "商品已创建",
    "product_updated": "商品已保存",
    "product_deleted": "商品已删除",
    "order_shipped": "订单已标记为发货",
    "order_cancelled": "订单已取消",
    "note_added": "备注已添加",
    "note_deleted": "备注已删除",
    "refund_created": "退款申请已提交",
    "refund_approved": "退款已同意",
    "refund_rejected": "退款已拒绝",
    "settings_saved": "设置已保存",
    "shipping_saved": "物流设置已保存",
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
