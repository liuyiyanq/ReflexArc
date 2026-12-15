"""Application entry point: dashboard, shop settings, internal endpoints, and module router assembly.

Run: uvicorn shop_admin.app:create_app --factory
Environment variables:
  DATABASE_URL  SQLAlchemy connection URL, e.g. mysql+pymysql://root:pw@mysql:3306/env_1
  REDIS_URL     e.g. redis://redis:6379/1, each environment instance uses a dedicated DB
  RESET_TOKEN   Required in X-Reset-Token when calling /__reset; disables /__reset if empty
"""

import hmac
import os
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from shop_admin import insights, orders, products, refunds
from shop_admin.schema import orders as orders_t
from shop_admin.schema import products as products_t
from shop_admin.schema import refunds as refunds_t
from shop_admin.state import AppState
from shop_admin.web import app_state, engine, redirect, redis_client, render

SETTINGS_KEY = "shop:settings"
DEFAULT_SETTINGS = {"shop_name": "Demo Shop", "notify_email": "", "notify_sms": "1", "notify_app": "1"}


def create_app(db: Engine | None = None, redis: Redis | None = None, reset_token: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = db or create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    app.state.redis = redis or Redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    app.state.reset_token = reset_token if reset_token is not None else os.environ.get("RESET_TOKEN", "")
    app.state.shop = AppState()

    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    for module in (products, orders, refunds, insights):
        app.include_router(module.router)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", exc.status_code, detail=exc.detail)

    @app.get("/")
    def dashboard(request: Request):
        return render(request, "dashboard.html", stats=dashboard_stats(request))

    @app.get("/settings")
    def settings_page(request: Request):
        return render(request, "settings.html", settings=load_settings(request))

    @app.post("/settings")
    def save_settings(
        request: Request,
        shop_name: str = Form(""),
        notify_email: str = Form(""),
        notify_sms: str = Form(""),
        notify_app: str = Form(""),
    ):
        values = {
            "shop_name": shop_name.strip(),
            "notify_email": notify_email.strip(),
            "notify_sms": "1" if notify_sms else "0",
            "notify_app": "1" if notify_app else "0",
        }
        errors = {}
        if not values["shop_name"]:
            errors["shop_name"] = "Please enter a shop name"
        if values["notify_email"] and "@" not in values["notify_email"]:
            errors["notify_email"] = "Invalid email format"
        if errors:
            return render(request, "settings.html", 400, settings=values, errors=errors)
        redis_client(request).hset(SETTINGS_KEY, mapping=values)
        return redirect("/settings", "settings_saved")

    @app.post("/__reset")
    def internal_reset(request: Request, seed: int = 0, now: str = ""):
        check_reset_token(request)
        try:
            frozen = datetime.fromisoformat(now) if now else None
        except ValueError as e:
            raise HTTPException(400, "now must be an ISO 8601 datetime") from e
        app_state(request).reset(seed, frozen)
        return {"ok": True}

    @app.get("/__health")
    def health(request: Request):
        try:
            with engine(request).connect() as conn:
                conn.execute(text("SELECT 1"))
            redis_client(request).ping()
        except Exception as e:
            return JSONResponse({"ok": False, "error": type(e).__name__}, status_code=503)
        return {"ok": True}

    return app


def check_reset_token(request: Request) -> None:
    """/__reset is only for envd: browsers do not have the token and receive 404 like any missing route."""
    expected = request.app.state.reset_token
    got = request.headers.get("X-Reset-Token", "")
    if not expected or not hmac.compare_digest(expected, got):
        raise HTTPException(404, "Not Found")


def dashboard_stats(request: Request) -> dict[str, int]:
    cache = app_state(request).cache
    if "dashboard" not in cache:
        with engine(request).connect() as conn:
            count = lambda t, cond: conn.execute(select(func.count()).select_from(t).where(cond)).scalar_one()  # noqa: E731
            cache["dashboard"] = {
                "to_ship": count(orders_t, orders_t.c.status == "paid"),
                "pending_refunds": count(refunds_t, refunds_t.c.status == "pending"),
                "on_sale": count(products_t, products_t.c.status == "on"),
                "low_stock": count(products_t, products_t.c.stock < 10),
            }
    return cache["dashboard"]


def load_settings(request: Request) -> dict[str, str]:
    return DEFAULT_SETTINGS | redis_client(request).hgetall(SETTINGS_KEY)
