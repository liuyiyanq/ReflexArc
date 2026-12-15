"""Business Dashboard: charts and key actions are rendered on Canvas.
The DOM contains only navigation, a few KPIs, and the annotation list.

Run: uvicorn dashboard.app:create_app --factory
Environment variables: DATABASE_URL, RESET_TOKEN (same as shop-admin); REDIS_URL is optional and unused by this app.
"""

import hmac
import json
import os
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlencode

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import create_engine, delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from dashboard.schema import alerts, annotations, daily, monthly, regions

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
MESSAGES = {
    "anomaly_on": "Marked as anomaly month",
    "anomaly_off": "Anomaly mark removed",
    "annotated": "Annotation added",
    "annotation_deleted": "Annotation deleted",
    "key_on": "Set as key region",
    "key_off": "Removed from key regions",
    "alert_saved": "Alert rule updated",
}
THRESHOLD_STEP = {"daily_revenue_min": 100}


class AppState:
    def __init__(self) -> None:
        self.frozen_now: datetime | None = None

    def now(self) -> datetime:
        return self.frozen_now or datetime.now().replace(microsecond=0)


def num(v: Decimal) -> float:
    return float(v)


def create_app(db: Engine | None = None, reset_token: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    engine = db or create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    token = reset_token if reset_token is not None else os.environ.get("RESET_TOKEN", "")
    state = AppState()
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    def render(request: Request, name: str, status: int = 200, **ctx):
        ctx.setdefault("msg", MESSAGES.get(request.query_params.get("msg", "")))
        return templates.TemplateResponse(request, name, ctx, status_code=status)

    def back(path: str, msg: str) -> RedirectResponse:
        return RedirectResponse(f"{path}?{urlencode({'msg': msg})}", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return render(request, "error.html", exc.status_code, detail=exc.detail)

    @app.get("/")
    def overview(request: Request):
        with engine.connect() as conn:
            rows = conn.execute(select(monthly).order_by(monthly.c.month)).mappings().all()
        chart = [{"month": r["month"], "revenue": num(r["revenue"]), "anomaly": r["anomaly"]} for r in rows]
        kpi = {"revenue": sum(r["revenue"] for r in rows), "orders": sum(r["orders"] for r in rows)}
        return render(request, "overview.html", chart=json.dumps(chart, ensure_ascii=False), kpi=kpi)

    @app.get("/month/{month}")
    def month_detail(request: Request, month: str):
        with engine.connect() as conn:
            m = conn.execute(select(monthly).where(monthly.c.month == month)).mappings().first()
            if m is None:
                raise HTTPException(404, "Month not found")
            days = conn.execute(select(daily).where(daily.c.month == month).order_by(daily.c.day)).mappings().all()
            notes = (
                conn.execute(
                    select(annotations)
                    .where(annotations.c.day.between(days[0]["day"], days[-1]["day"]))
                    .order_by(annotations.c.day, annotations.c.id)
                )
                .mappings()
                .all()
            )
        chart = {
            "month": month,
            "anomaly": m["anomaly"],
            "days": [{"day": d["day"].isoformat(), "revenue": num(d["revenue"])} for d in days],
            "notes": sorted({n["day"].isoformat() for n in notes}),
        }
        return render(request, "month.html", month=month, chart=json.dumps(chart, ensure_ascii=False), notes=notes)

    @app.post("/month/{month}/anomaly")
    def set_anomaly(month: str, value: int = Form(...)):
        with engine.begin() as conn:
            r = conn.execute(update(monthly).where(monthly.c.month == month).values(anomaly=1 if value else 0))
        if r.rowcount == 0:
            raise HTTPException(404, "Month not found")
        return back(f"/month/{month}", "anomaly_on" if value else "anomaly_off")

    @app.post("/annotations")
    def add_annotation(day: str = Form(...), content: str = Form("")):
        content = content.strip()
        try:
            d = date.fromisoformat(day)
        except ValueError as e:
            raise HTTPException(400, "Invalid date") from e
        if not content:
            return RedirectResponse(f"/month/{d:%Y-%m}", status_code=303)
        with engine.begin() as conn:
            if conn.execute(select(daily.c.day).where(daily.c.day == d)).first() is None:
                raise HTTPException(404, "Date is outside data range")
            conn.execute(insert(annotations).values(day=d, content=content[:100], created_at=state.now()))
        return back(f"/month/{d:%Y-%m}", "annotated")

    @app.post("/annotations/{note_id}/delete")
    def delete_annotation(note_id: int):
        with engine.begin() as conn:
            day = conn.execute(select(annotations.c.day).where(annotations.c.id == note_id)).scalar_one_or_none()
            if day is None:
                raise HTTPException(404, "Annotation not found")
            conn.execute(delete(annotations).where(annotations.c.id == note_id))
        return back(f"/month/{day:%Y-%m}", "annotation_deleted")

    @app.get("/report")
    def report(request: Request):
        with engine.connect() as conn:
            months = conn.execute(select(monthly).order_by(monthly.c.month)).mappings().all()
            regs = conn.execute(select(regions).order_by(regions.c.revenue.desc())).mappings().all()
        return render(request, "report.html", months=months, regs=regs)

    @app.get("/regions")
    def region_page(request: Request):
        with engine.connect() as conn:
            rows = conn.execute(select(regions).order_by(regions.c.revenue.desc())).mappings().all()
        total = sum(r["revenue"] for r in rows)
        chart = [
            {
                "name": r["name"],
                "revenue": num(r["revenue"]),
                "share": round(num(r["revenue"] / total) * 100, 1),
                "key": r["key_region"],
            }
            for r in rows
        ]
        return render(request, "regions.html", chart=json.dumps(chart, ensure_ascii=False))

    @app.post("/regions/{name}/key")
    def set_key_region(name: str, value: int = Form(...)):
        with engine.begin() as conn:
            r = conn.execute(update(regions).where(regions.c.name == name).values(key_region=1 if value else 0))
        if r.rowcount == 0:
            raise HTTPException(404, "Region not found")
        return back("/regions", "key_on" if value else "key_off")

    @app.get("/alerts")
    def alert_page(request: Request):
        with engine.connect() as conn:
            rows = conn.execute(select(alerts).order_by(alerts.c.id)).mappings().all()
        chart = [
            {
                "id": r["id"],
                "name": r["name"],
                "threshold": r["threshold"],
                "enabled": r["enabled"],
                "step": THRESHOLD_STEP.get(r["metric"], 1),
            }
            for r in rows
        ]
        return render(request, "alerts.html", chart=json.dumps(chart, ensure_ascii=False))

    @app.post("/alerts/{alert_id}")
    def update_alert(alert_id: int, enabled: int | None = Form(None), delta: int | None = Form(None)):
        with engine.begin() as conn:
            row = conn.execute(select(alerts).where(alerts.c.id == alert_id)).mappings().first()
            if row is None:
                raise HTTPException(404, "Alert rule not found")
            values = {}
            if enabled is not None:
                values["enabled"] = 1 if enabled else 0
            if delta is not None:
                step = THRESHOLD_STEP.get(row["metric"], 1)
                values["threshold"] = max(0, row["threshold"] + (step if delta > 0 else -step))
            if values:
                conn.execute(update(alerts).where(alerts.c.id == alert_id).values(**values))
        return back("/alerts", "alert_saved")

    @app.post("/__reset")
    def internal_reset(request: Request, seed: int = 0, now: str = ""):
        got = request.headers.get("X-Reset-Token", "")
        if not token or not hmac.compare_digest(token, got):
            raise HTTPException(404, "Not Found")
        try:
            state.frozen_now = datetime.fromisoformat(now) if now else None
        except ValueError as e:
            raise HTTPException(400, "now must be an ISO 8601 timestamp") from e
        return {"ok": True}

    @app.get("/__health")
    def health():
        try:
            with engine.connect() as conn:
                conn.execute(text("SELECT 1"))
                conn.execute(select(func.count()).select_from(monthly)).scalar_one()
        except Exception as e:
            return JSONResponse({"ok": False, "error": type(e).__name__}, status_code=503)
        return {"ok": True}

    return app
