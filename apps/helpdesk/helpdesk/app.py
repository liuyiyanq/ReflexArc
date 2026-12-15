"""Tickets & Approvals: ticket list (pagination, multi-filter, bulk actions), ticket detail
(autocomplete assignment, status transitions, comments), and approval decisions; plus a Canvas
ticket statistics chart, an iframe knowledge base, and closed Shadow DOM on-call settings.

Run: uvicorn helpdesk.app:create_app --factory
Env: DATABASE_URL, RESET_TOKEN; REDIS_URL is optional and unused by this app.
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
from helpdesk.schema import approvals, comments, daily_stats, duty, kb_articles, prefs, tickets

PAGE_SIZE = 10
STATUS = {"open": "Open", "in_progress": "In Progress", "resolved": "Resolved", "closed": "Closed"}
PRIORITY = {"low": "Low", "normal": "Normal", "high": "High", "urgent": "Urgent"}
KIND = {"leave": "Leave", "expense": "Expense", "purchase": "Purchase"}
DECISION = {"pending": "Pending", "approved": "Approved", "rejected": "Rejected"}
MESSAGES = {
    "created": "Ticket created",
    "assigned": "Assignee updated",
    "priority": "Priority updated",
    "status": "Ticket status updated",
    "commented": "Comment posted",
    "bulk": "Bulk action completed",
    "decided": "Decision submitted",
    "saved": "On-call settings saved",
    "kb": "Article updated",
    "kb_created": "Article created",
}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
SWITCHES = {"auto_assign": "Auto-assign", "sms_remind": "SMS alerts"}

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(
    STATUS=STATUS, PRIORITY=PRIORITY, KIND=KIND, DECISION=DECISION, AGENTS=AGENTS, USER=CURRENT_USER
)
templates.env.filters["no"] = lambda i: f"T-{1000 + i}"
templates.env.filters["fmt_day"] = lambda d: datetime.strptime(d, "%Y-%m-%d").strftime("%b %d").replace(" 0", " ")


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
            raise HTTPException(404, "Ticket not found")
        return row

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        name = "kb_error.html" if request.url.path.startswith("/kb/frame") else "error.html"
        return render(request, name, exc.status_code, detail=exc.detail)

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
            raise HTTPException(400, "Please enter both title and requester")
        if category not in CATEGORIES or priority not in PRIORITY:
            raise HTTPException(400, "Invalid category or priority")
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
            raise HTTPException(400, "Please select an assignee from the suggestions")
        with engine.begin() as conn:
            if get_ticket(conn, ticket_id)["status"] == "closed":
                raise HTTPException(400, "Closed tickets cannot be assigned")
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(assignee=assignee, updated_at=now()))
        return back(f"/tickets/{ticket_id}", "assigned")

    @app.post("/tickets/{ticket_id}/priority")
    def set_priority(ticket_id: int, priority: str = Form("")):
        if priority not in PRIORITY:
            raise HTTPException(400, "Invalid priority")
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
                    raise HTTPException(400, "Please assign an agent first")
                values = {"status": "in_progress"}
            elif action == "resolve" and cur in ("open", "in_progress"):
                if not resolution.strip():
                    raise HTTPException(400, "Please enter resolution notes")
                values = {"status": "resolved", "resolution": resolution.strip()}
            elif action == "close" and cur != "closed":
                values = {"status": "closed"}
            elif action == "reopen" and cur in ("resolved", "closed"):
                values = {"status": "open", "resolution": ""}
            else:
                raise HTTPException(400, f"Action not allowed in current status ({STATUS[cur]})")
            conn.execute(update(tickets).where(tickets.c.id == ticket_id).values(**values, updated_at=now()))
        return back(f"/tickets/{ticket_id}", "status")

    @app.post("/tickets/{ticket_id}/comments")
    def add_comment(ticket_id: int, body: str = Form(""), internal: str = Form("0")):
        if not body.strip():
            raise HTTPException(400, "Comment cannot be empty")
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
            raise HTTPException(400, "Please select at least one ticket")
        with engine.begin() as conn:
            if action == "assign":
                if assignee not in AGENTS:
                    raise HTTPException(400, "Please select an assignee")
                stmt = update(tickets).where(tickets.c.id.in_(ids), tickets.c.status != "closed")
                conn.execute(stmt.values(assignee=assignee, updated_at=now()))
            elif action == "close":
                stmt = update(tickets).where(tickets.c.id.in_(ids), tickets.c.status != "closed")
                conn.execute(stmt.values(status="closed", updated_at=now()))
            else:
                raise HTTPException(400, "Please select a bulk action")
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
            raise HTTPException(404, "Approval request not found")
        return render(request, "approval.html", a=a)

    @app.post("/approvals/{approval_id}/decide")
    def decide(approval_id: int, decision: str = Form(""), comment: str = Form("")):
        if decision not in ("approved", "rejected"):
            raise HTTPException(400, "Invalid decision")
        if decision == "rejected" and not comment.strip():
            raise HTTPException(400, "Please provide a reason when rejecting")
        with engine.begin() as conn:
            a = conn.execute(select(approvals).where(approvals.c.id == approval_id)).mappings().first()
            if a is None:
                raise HTTPException(404, "Approval request not found")
            if a["status"] != "pending":
                raise HTTPException(400, "This approval request has already been decided")
            conn.execute(
                update(approvals)
                .where(approvals.c.id == approval_id)
                .values(status=decision, comment=comment.strip()[:128], decided_at=now())
            )
        return back(f"/approvals/{approval_id}", "decided")

    @app.get("/stats")
    def stats(request: Request):
        with engine.connect() as conn:
            daily = conn.execute(
                select(daily_stats.c.day, func.sum(daily_stats.c.count))
                .group_by(daily_stats.c.day)
                .order_by(daily_stats.c.day)
            )
            series = [{"day": d, "n": int(n)} for d, n in daily]
        return render(request, "stats.html", series=series)

    @app.get("/stats/{day}")
    def stats_detail(request: Request, day: str):
        with engine.connect() as conn:
            rows = conn.execute(
                select(daily_stats.c.category, daily_stats.c.count).where(daily_stats.c.day == day)
            ).all()
        if not rows:
            raise HTTPException(404, "No statistics available for this date")
        by = dict(rows)
        rows = [(c, by.get(c, 0)) for c in CATEGORIES]
        return render(request, "stats_day.html", day=day, rows=rows, total=sum(by.values()))

    @app.get("/kb")
    def kb_page(request: Request):
        return render(request, "kb.html")

    @app.get("/kb/frame")
    def kb_list(request: Request):
        with engine.connect() as conn:
            rows = conn.execute(select(kb_articles).order_by(kb_articles.c.id)).mappings().all()
        return render(request, "kb_list.html", rows=rows)

    @app.get("/kb/frame/new")
    def kb_new(request: Request):
        return render(request, "kb_new.html")

    @app.get("/kb/frame/{article_id}")
    def kb_view(request: Request, article_id: int):
        with engine.connect() as conn:
            a = conn.execute(select(kb_articles).where(kb_articles.c.id == article_id)).mappings().first()
        if a is None:
            raise HTTPException(404, "Article not found")
        return render(request, "kb_view.html", a=a)

    @app.post("/kb/frame")
    def kb_create(title: str = Form(""), body: str = Form(""), publish: str = Form("")):
        title = title.strip()
        if not title:
            raise HTTPException(400, "Please enter a title")
        with engine.begin() as conn:
            conn.execute(
                insert(kb_articles).values(
                    title=title[:32],
                    body=body.strip(),
                    status="published" if publish == "1" else "draft",
                    updated_at=now(),
                )
            )
        return back("/kb/frame", "kb_created")

    @app.post("/kb/frame/{article_id}/publish")
    def kb_publish(article_id: int):
        with engine.begin() as conn:
            a = conn.execute(select(kb_articles).where(kb_articles.c.id == article_id)).mappings().first()
            if a is None:
                raise HTTPException(404, "Article not found")
            status = "draft" if a["status"] == "published" else "published"
            conn.execute(
                update(kb_articles).where(kb_articles.c.id == article_id).values(status=status, updated_at=now())
            )
        return back("/kb/frame", "kb")

    @app.get("/duty")
    def duty_page(request: Request):
        with engine.connect() as conn:
            agents = dict(conn.execute(select(duty.c.weekday, duty.c.agent)).all())
            p = dict(conn.execute(select(prefs.c.name, prefs.c.value)).all())
        return render(request, "duty.html", agents=agents, p=p, weekdays=WEEKDAYS, switches=SWITCHES)

    @app.post("/duty")
    async def save_duty(request: Request):
        form = await request.form()
        with engine.begin() as conn:
            for i in range(1, 8):
                who = str(form.get(f"day{i}", ""))
                if who not in AGENTS:
                    raise HTTPException(400, f"Invalid on-call agent for {WEEKDAYS[i - 1]}")
                conn.execute(update(duty).where(duty.c.weekday == i).values(agent=who))
            for k in SWITCHES:
                v = "on" if form.get(k) == "on" else "off"
                conn.execute(update(prefs).where(prefs.c.name == k).values(value=v))
        return back("/duty", "saved")

    @app.post("/__reset")
    def internal_reset(request: Request, seed: int = 0, now: str = ""):
        got = request.headers.get("X-Reset-Token", "")
        if not token or not hmac.compare_digest(token, got):
            raise HTTPException(404, "Not Found")
        try:
            frozen["now"] = datetime.fromisoformat(now) if now else None
        except ValueError as e:
            raise HTTPException(400, "now must be an ISO 8601 timestamp") from e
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
