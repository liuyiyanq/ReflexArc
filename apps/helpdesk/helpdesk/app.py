"""工单与审批：工单列表（分页、多条件筛选、批量操作）、工单详情（自动补全指派、状态流转、评论），审批单的同意和驳回。

启动：uvicorn helpdesk.app:create_app --factory
环境变量：DATABASE_URL、RESET_TOKEN；REDIS_URL 可选，本应用不使用 Redis。
"""

import hmac
import math
import os
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import create_engine, func, insert, select, text, update
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from helpdesk.fixture import AGENTS, CATEGORIES, CURRENT_USER
from helpdesk.schema import approvals, comments, tickets

PAGE_SIZE = 10
STATUS = {"open": "待处理", "in_progress": "处理中", "resolved": "已解决", "closed": "已关闭"}
PRIORITY = {"low": "低", "normal": "普通", "high": "高", "urgent": "紧急"}
KIND = {"leave": "请假", "expense": "报销", "purchase": "采购"}
DECISION = {"pending": "待审批", "approved": "已同意", "rejected": "已驳回"}
MESSAGES = {
    "created": "工单已创建",
    "assigned": "已指派处理人",
    "priority": "优先级已更新",
    "status": "工单状态已更新",
    "commented": "评论已发布",
    "bulk": "批量操作已完成",
    "decided": "审批已提交",
}

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(
    STATUS=STATUS, PRIORITY=PRIORITY, KIND=KIND, DECISION=DECISION, AGENTS=AGENTS, USER=CURRENT_USER
)
templates.env.filters["no"] = lambda i: f"T-{1000 + i}"


def create_app(db: Engine | None = None, reset_token: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    engine = db or create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    token = reset_token if reset_token is not None else os.environ.get("RESET_TOKEN", "")
    frozen: dict[str, datetime | None] = {"now": None}
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    def now() -> datetime:
        return frozen["now"] or datetime.now().replace(microsecond=0)

    def render(request: Request, name: str, code: int = 200, **ctx):
        ctx.setdefault("msg", MESSAGES.get(request.query_params.get("msg", "")))
        return templates.TemplateResponse(request, name, ctx, status_code=code)

    def back(path: str, msg: str) -> RedirectResponse:
        return RedirectResponse(f"{path}{'&' if '?' in path else '?'}{urlencode({'msg': msg})}", status_code=303)

    def get_ticket(conn, ticket_id: int):
        row = conn.execute(select(tickets).where(tickets.c.id == ticket_id)).mappings().first()
        if row is None:
            raise HTTPException(404, "工单不存在")
        return row

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", exc.status_code, detail=exc.detail)

    @app.get("/")
    def home():
        return RedirectResponse("/tickets", status_code=302)

    @app.get("/tickets")
    def ticket_list(
        request: Request, status: str = "", priority: str = "", assignee: str = "", q: str = "", page: int = 1
    ):
        cond = []
        if status in STATUS:
            cond.append(tickets.c.status == status)
        if priority in PRIORITY:
            cond.append(tickets.c.priority == priority)
        if assignee == "none":
            cond.append(tickets.c.assignee == "")
        elif assignee in AGENTS:
            cond.append(tickets.c.assignee == assignee)
        if q.strip():
            cond.append(tickets.c.title.contains(q.strip()))
        with engine.connect() as conn:
            total = conn.execute(select(func.count()).select_from(tickets).where(*cond)).scalar_one()
            pages = max(1, math.ceil(total / PAGE_SIZE))
            page = min(max(1, page), pages)
            rows = (
                conn.execute(
                    select(tickets)
                    .where(*cond)
                    .order_by(tickets.c.id.desc())
                    .limit(PAGE_SIZE)
                    .offset((page - 1) * PAGE_SIZE)
                )
                .mappings()
                .all()
            )
        filters = {"status": status, "priority": priority, "assignee": assignee, "q": q}
        query = {k: v for k, v in filters.items() if v}
        return render(
            request,
            "tickets.html",
            rows=rows,
            f=filters,
            total=total,
            page=page,
            pages=pages,
            prev_link=f"/tickets?{urlencode({**query, 'page': page - 1})}",
            next_link=f"/tickets?{urlencode({**query, 'page': page + 1})}",
            here=f"/tickets?{urlencode({**query, 'page': page})}",
        )

    @app.get("/tickets/new")
    def new_ticket(request: Request):
        return render(request, "ticket_new.html", categories=CATEGORIES)

    @app.post("/tickets")
    def create_ticket(
        title: str = Form(""),
        requester: str = Form(""),
        category: str = Form(""),
        priority: str = Form("normal"),
        description: str = Form(""),
    ):
        title, requester = title.strip(), requester.strip()
        if not title or not requester:
            raise HTTPException(400, "请填写标题和提交人")
        if category not in CATEGORIES or priority not in PRIORITY:
            raise HTTPException(400, "分类或优先级不合法")
        t = now()
        with engine.begin() as conn:
            r = conn.execute(
                insert(tickets).values(
                    title=title[:64],
                    requester=requester[:16],
                    category=category,
                    priority=priority,
                    status="open",
                    assignee="",
                    description=description.strip(),
                    resolution="",
                    created_at=t,
                    updated_at=t,
                )
            )
        return back(f"/tickets/{r.inserted_primary_key[0]}", "created")

    @app.get("/tickets/{ticket_id}")
    def ticket_detail(request: Request, ticket_id: int):
        with engine.connect() as conn:
            t = get_ticket(conn, ticket_id)
            cs = (
                conn.execute(select(comments).where(comments.c.ticket_id == ticket_id).order_by(comments.c.id))
                .mappings()
                .all()
            )
        return render(request, "ticket.html", t=t, comments=cs)

    @app.post("/tickets/{ticket_id}/assign")
    def assign(ticket_id: int, assignee: str = Form("")):
        if assignee not in AGENTS:
            raise HTTPException(400, "请从候选列表中选择处理人")
        with engine.begin() as conn:
            if get_ticket(conn, ticket_id)["status"] == "closed":
                raise HTTPException(400, "已关闭的工单不能指派")
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(assignee=assignee, updated_at=now()))
        return back(f"/tickets/{ticket_id}", "assigned")

    @app.post("/tickets/{ticket_id}/priority")
    def set_priority(ticket_id: int, priority: str = Form("")):
        if priority not in PRIORITY:
            raise HTTPException(400, "优先级不合法")
        with engine.begin() as conn:
            get_ticket(conn, ticket_id)
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(priority=priority, updated_at=now()))
        return back(f"/tickets/{ticket_id}", "priority")

    @app.post("/tickets/{ticket_id}/status")
    def change_status(ticket_id: int, action: str = Form(""), resolution: str = Form("")):
        with engine.begin() as conn:
            t = get_ticket(conn, ticket_id)
            cur = t["status"]
            if action == "start" and cur == "open":
                if not t["assignee"]:
                    raise HTTPException(400, "请先指派处理人")
                values = {"status": "in_progress"}
            elif action == "resolve" and cur in ("open", "in_progress"):
                if not resolution.strip():
                    raise HTTPException(400, "请填写解决说明")
                values = {"status": "resolved", "resolution": resolution.strip()}
            elif action == "close" and cur != "closed":
                values = {"status": "closed"}
            elif action == "reopen" and cur in ("resolved", "closed"):
                values = {"status": "open", "resolution": ""}
            else:
                raise HTTPException(400, f"当前状态（{STATUS[cur]}）不能执行这个操作")
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(**values, updated_at=now()))
        return back(f"/tickets/{ticket_id}", "status")

    @app.post("/tickets/{ticket_id}/comments")
    def add_comment(ticket_id: int, body: str = Form(""), internal: str = Form("0")):
        if not body.strip():
            raise HTTPException(400, "评论内容不能为空")
        with engine.begin() as conn:
            get_ticket(conn, ticket_id)
            conn.execute(
                insert(comments).values(
                    ticket_id=ticket_id,
                    author=CURRENT_USER,
                    body=body.strip(),
                    internal=1 if internal == "1" else 0,
                    created_at=now(),
                )
            )
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(updated_at=now()))
        return back(f"/tickets/{ticket_id}", "commented")

    @app.post("/tickets/bulk")
    async def bulk(request: Request):
        form = await request.form()
        ids = [int(i) for i in form.getlist("ids") if str(i).isdigit()]
        action, assignee = form.get("action", ""), form.get("assignee", "")
        if not ids:
            raise HTTPException(400, "请先勾选工单")
        with engine.begin() as conn:
            if action == "assign":
                if assignee not in AGENTS:
                    raise HTTPException(400, "请选择处理人")
                stmt = update(tickets).where(tickets.c.id.in_(ids), tickets.c.status != "closed")
                conn.execute(stmt.values(assignee=assignee, updated_at=now()))
            elif action == "close":
                stmt = update(tickets).where(tickets.c.id.in_(ids), tickets.c.status != "closed")
                conn.execute(stmt.values(status="closed", updated_at=now()))
            else:
                raise HTTPException(400, "请选择批量操作")
        ret = str(form.get("back", "/tickets"))
        return back(ret if ret.startswith("/tickets") else "/tickets", "bulk")

    @app.get("/approvals")
    def approval_list(request: Request, tab: str = "pending"):
        tab = "done" if tab == "done" else "pending"
        cond = approvals.c.status == "pending" if tab == "pending" else approvals.c.status != "pending"
        with engine.connect() as conn:
            rows = conn.execute(select(approvals).where(cond).order_by(approvals.c.id)).mappings().all()
            pending = conn.execute(
                select(func.count()).select_from(approvals).where(approvals.c.status == "pending")
            ).scalar_one()
        return render(request, "approvals.html", rows=rows, tab=tab, pending=pending)

    @app.get("/approvals/{approval_id}")
    def approval_detail(request: Request, approval_id: int):
        with engine.connect() as conn:
            a = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
        if a is None:
            raise HTTPException(404, "审批单不存在")
        return render(request, "approval.html", a=a)

    @app.post("/approvals/{approval_id}/decide")
    def decide(approval_id: int, decision: str = Form(""), comment: str = Form("")):
        if decision not in ("approved", "rejected"):
            raise HTTPException(400, "审批结果不合法")
        if decision == "rejected" and not comment.strip():
            raise HTTPException(400, "驳回时请填写原因")
        with engine.begin() as conn:
            a = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
            if a is None:
                raise HTTPException(404, "审批单不存在")
            if a["status"] != "pending":
                raise HTTPException(400, "这张审批单已经处理过")
            conn.execute(
                update(approvals)
                .where(approvals.c.id == approval_id)
                .values(status=decision, comment=comment.strip()[:128], decided_at=now())
            )
        return back(f"/approvals/{approval_id}", "decided")

    @app.post("/__reset")
    def internal_reset(request: Request, seed: int = 0, now: str = ""):
        got = request.headers.get("X-Reset-Token", "")
        if not token or not hmac.compare_digest(token, got):
            raise HTTPException(404, "Not Found")
        try:
            frozen["now"] = datetime.fromisoformat(now) if now else None
        except ValueError as e:
            raise HTTPException(400, "now 须为 ISO 8601 时间") from e
        return {"ok": True}

    @app.get("/__health")
    def health():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
        except Exception as e:
            return JSONResponse({"ok": False, "error": type(e).__name__}, status_code=503)
        return {"ok": True}

    return app
