"""Content management: article list and title use standard DOM; the body editor lives in a same-origin iframe,
while tags, category, publish status, and featured controls are closed Shadow DOM components.

Start: uvicorn cms.app:create_app --factory
Env vars: DATABASE_URL, RESET_TOKEN; REDIS_URL is optional (unused by this app).
"""

import hmac
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import create_engine, delete, insert, select, text, update
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from cms.fixture import CATEGORIES
from cms.schema import articles

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
STATUS = {"draft": "Draft", "published": "Published"}
MESSAGES = {"saved": "Article saved", "created": "Article created", "deleted": "Article deleted"}
templates.env.globals.update(STATUS=STATUS)

# Keep only tags that the editor can emit (stripping attributes) to prevent scripts or malformed HTML
_ALLOWED = {"p", "br", "hr", "b", "strong", "i", "em", "h2", "h3", "ul", "ol", "li"}
_TAG = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9]*)[^>]*>")


def _keep(m: re.Match) -> str:
    slash, name = m.group(1), m.group(2).lower()
    name = "p" if name == "div" else name
    return f"<{slash}{name}>" if name in _ALLOWED else ""


def clean_body(html: str) -> str:
    return _TAG.sub(_keep, html).strip()


def clean_tags(raw: str) -> str:
    seen: list[str] = []
    for t in raw.replace("\uff0c", ",").split(","):
        t = t.strip()[:16]
        if t and t not in seen:
            seen.append(t)
    return ",".join(seen)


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

    def get_article(conn, article_id: int):
        row = conn.execute(select(articles).where(articles.c.id == article_id)).mappings().first()
        if row is None:
            raise HTTPException(404, "Article not found")
        return row

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", exc.status_code, detail=exc.detail)

    @app.get("/")
    def article_list(request: Request, status: str = ""):
        stmt = select(articles).order_by(articles.c.id)
        if status in STATUS:
            stmt = stmt.where(articles.c.status == status)
        with engine.connect() as conn:
            rows = conn.execute(stmt).mappings().all()
        return render(request, "list.html", rows=rows, status=status)

    @app.get("/articles/new")
    def new_article(request: Request):
        empty = {
            "id": None,
            "title": "",
            "category": CATEGORIES[0],
            "tags": "",
            "status": "draft",
            "featured": 0,
            "body": "",
        }
        return render(request, "edit.html", a=empty, categories=CATEGORIES)

    @app.get("/articles/{article_id}/edit")
    def edit_article(request: Request, article_id: int):
        with engine.connect() as conn:
            a = get_article(conn, article_id)
        return render(request, "edit.html", a=a, categories=CATEGORIES)

    @app.get("/articles/{article_id}/body")
    @app.get("/articles/new/body")
    def body_frame(request: Request, article_id: int | None = None):
        body = ""
        if article_id is not None:
            with engine.connect() as conn:
                body = get_article(conn, article_id)["body"]
        return templates.TemplateResponse(request, "body_frame.html", {"body": body})

    def values(title: str, category: str, tags: str, status: str, featured: str, body: str) -> dict:
        title = title.strip()
        if not title:
            raise HTTPException(400, "Title is required")
        if category not in CATEGORIES:
            raise HTTPException(400, "Invalid category")
        return {
            "title": title[:64],
            "category": category,
            "tags": clean_tags(tags),
            "status": "published" if status == "published" else "draft",
            "featured": 1 if featured == "1" else 0,
            "body": clean_body(body),
            "updated_at": now(),
        }

    @app.post("/articles")
    def create_article(
        title: str = Form(""),
        category: str = Form(""),
        tags: str = Form(""),
        status: str = Form("draft"),
        featured: str = Form("0"),
        body: str = Form(""),
    ):
        with engine.begin() as conn:
            r = conn.execute(insert(articles).values(**values(title, category, tags, status, featured, body)))
        return RedirectResponse(
            f"/articles/{r.inserted_primary_key[0]}/edit?{urlencode({'msg': 'created'})}", status_code=303
        )

    @app.post("/articles/{article_id}")
    def save_article(
        article_id: int,
        title: str = Form(""),
        category: str = Form(""),
        tags: str = Form(""),
        status: str = Form("draft"),
        featured: str = Form("0"),
        body: str = Form(""),
    ):
        with engine.begin() as conn:
            get_article(conn, article_id)
            conn.execute(
                update(articles)
                .where(articles.c.id == article_id)
                .values(**values(title, category, tags, status, featured, body))
            )
        return RedirectResponse(f"/articles/{article_id}/edit?{urlencode({'msg': 'saved'})}", status_code=303)

    @app.post("/articles/{article_id}/delete")
    def delete_article(article_id: int):
        with engine.begin() as conn:
            get_article(conn, article_id)
            conn.execute(delete(articles).where(articles.c.id == article_id))
        return RedirectResponse(f"/?{urlencode({'msg': 'deleted'})}", status_code=303)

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
