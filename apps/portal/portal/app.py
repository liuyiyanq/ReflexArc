"""Enterprise Portal: Canvas traffic chart on the home page, meeting room booking grid,
paginated directory, iframe notice management, closed Shadow DOM notification settings,
and a profile form.

Run: uvicorn portal.app:create_app --factory
Env vars: DATABASE_URL, RESET_TOKEN; REDIS_URL is optional (unused by this app).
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
from sqlalchemy import create_engine, delete, func, insert, select, text, update
from sqlalchemy.engine import Engine
from starlette.exceptions import HTTPException as StarletteHTTPException

from portal.fixture import CHANNELS, CURRENT_USER, DAYS, DEPTS, FIRST_HOUR, LAST_HOUR, ROOMS
from portal.schema import bookings, notices, people, prefs, visits

PAGE_SIZE = 10
NOTIFY = {
    "email_notify": "Email Notifications",
    "sms_notify": "SMS Notifications",
    "app_notify": "App Push",
    "weekly_digest": "Weekly Digest",
}
LANGUAGES = ["Simplified Chinese", "Traditional Chinese", "English"]
MESSAGES = {
    "booked": "Booking confirmed",
    "cancelled": "Booking cancelled",
    "saved": "Settings saved",
    "profile": "Profile saved",
    "notice": "Notice updated",
    "created": "Notice created",
}
MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.globals.update(USER=CURRENT_USER, ROOMS=ROOMS, DEPTS=DEPTS)
templates.env.filters["short_day"] = lambda d: f"{MONTHS[int(d[5:7]) - 1]} {int(d[8:10])}"
templates.env.filters["weekday"] = lambda d: WEEKDAYS[datetime.fromisoformat(d).weekday()]


def create_app(db: Engine | None = None, reset_token: str | None = None) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    engine = db or create_engine(os.environ["DATABASE_URL"], pool_pre_ping=True)
    token = reset_token if reset_token is not None else os.environ.get("RESET_TOKEN", "")
    frozen: dict[str, datetime | None] = {"now": None}
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")

    def now() -> datetime:
        return frozen["now"] or datetime.now().replace(microsecond=0)

    def today() -> str:
        d = now().date().isoformat()
        return d if d in DAYS else DAYS[0]

    def render(request: Request, name: str, code: int = 200, **ctx):
        ctx.setdefault("msg", MESSAGES.get(request.query_params.get("msg", "")))
        return templates.TemplateResponse(request, name, ctx, status_code=code)

    def back(path: str, msg: str) -> RedirectResponse:
        return RedirectResponse(f"{path}{'&' if '?' in path else '?'}{urlencode({'msg': msg})}", status_code=303)

    def load_prefs(conn) -> dict[str, str]:
        return {r.name: r.value for r in conn.execute(select(prefs))}

    @app.exception_handler(StarletteHTTPException)
    def http_error(request: Request, exc: StarletteHTTPException):
        if request.url.path.startswith("/__"):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        name = "frame_error.html" if request.url.path.startswith("/notices/frame") else "error.html"
        return render(request, name, exc.status_code, detail=exc.detail)

    @app.get("/")
    def home(request: Request):
        with engine.connect() as conn:
            daily = conn.execute(
                select(visits.c.day, func.sum(visits.c.pv)).group_by(visits.c.day).order_by(visits.c.day)
            )
            series = [{"day": d, "pv": int(pv)} for d, pv in daily]
            pinned = conn.execute(
                select(notices.c.title)
                .where(notices.c.pinned == 1, notices.c.status == "published")
                .order_by(notices.c.id)
            ).scalars()
            mine = (
                conn.execute(
                    select(bookings)
                    .where(bookings.c.owner == CURRENT_USER, bookings.c.day == today())
                    .order_by(bookings.c.start_hour)
                )
                .mappings()
                .all()
            )
            return render(request, "home.html", series=series, pinned=list(pinned), mine=mine, today=today())

    @app.get("/visits/{day}")
    def visit_detail(request: Request, day: str):
        with engine.connect() as conn:
            rows = conn.execute(select(visits.c.channel, visits.c.pv).where(visits.c.day == day)).all()
        if not rows:
            raise HTTPException(404, "No visit data for this date")
        by = dict(rows)
        rows = [(c, by.get(c, 0)) for c in CHANNELS]
        return render(request, "visits.html", day=day, rows=rows, total=sum(by.values()))

    @app.get("/rooms")
    def rooms(request: Request, day: str = ""):
        day = day if day in DAYS else today()
        with engine.connect() as conn:
            rows = conn.execute(select(bookings).where(bookings.c.day == day)).mappings().all()
        grid = {}
        for b in rows:
            grid[(b["room"], b["start_hour"])] = b
            for h in range(b["start_hour"] + 1, b["start_hour"] + b["hours"]):
                grid[(b["room"], h)] = "covered"
        i = DAYS.index(day)
        return render(
            request,
            "rooms.html",
            day=day,
            days=DAYS,
            grid=grid,
            hours=range(FIRST_HOUR, LAST_HOUR),
            prev_day=DAYS[i - 1] if i > 0 else None,
            next_day=DAYS[i + 1] if i < len(DAYS) - 1 else None,
        )

    @app.post("/rooms/book")
    def book(
        room: str = Form(""), day: str = Form(""), hour: int = Form(0), hours: int = Form(1), title: str = Form("")
    ):
        title = title.strip()
        if room not in ROOMS or day not in DAYS or not FIRST_HOUR <= hour < LAST_HOUR or hours not in (1, 2, 3):
            raise HTTPException(400, "Invalid booking parameters")
        if not title:
            raise HTTPException(400, "Please enter a meeting title")
        if hour + hours > LAST_HOUR:
            raise HTTPException(400, f"Meeting rooms are only open until {LAST_HOUR}:00")
        end = hour + hours
        with engine.begin() as conn:
            clash = conn.execute(
                select(func.count())
                .select_from(bookings)
                .where(
                    bookings.c.room == room,
                    bookings.c.day == day,
                    bookings.c.start_hour < end,
                    bookings.c.start_hour + bookings.c.hours > hour,
                )
            ).scalar_one()
            if clash:
                raise HTTPException(409, "This time slot is already booked")
            conn.execute(
                insert(bookings).values(
                    room=room, day=day, start_hour=hour, hours=hours, title=title[:32], owner=CURRENT_USER
                )
            )
        return back(f"/rooms?{urlencode({'day': day})}", "booked")

    @app.post("/bookings/{booking_id}/cancel")
    def cancel(booking_id: int):
        with engine.begin() as conn:
            b = conn.execute(select(bookings).where(bookings.c.id == booking_id)).mappings().first()
            if b is None:
                raise HTTPException(404, "Booking not found")
            if b["owner"] != CURRENT_USER:
                raise HTTPException(403, "You can only cancel your own bookings")
            conn.execute(delete(bookings).where(bookings.c.id == booking_id))
        return back(f"/rooms?{urlencode({'day': b['day']})}", "cancelled")

    @app.get("/people")
    def people_list(request: Request, dept: str = "", q: str = "", page: int = 1):
        cond = []
        if dept in DEPTS:
            cond.append(people.c.dept == dept)
        if q.strip():
            cond.append(people.c.name.contains(q.strip()))
        with engine.connect() as conn:
            total = conn.execute(select(func.count()).select_from(people).where(*cond)).scalar_one()
            pages = max(1, math.ceil(total / PAGE_SIZE))
            page = min(max(1, page), pages)
            rows = (
                conn.execute(
                    select(people).where(*cond).order_by(people.c.id).limit(PAGE_SIZE).offset((page - 1) * PAGE_SIZE)
                )
                .mappings()
                .all()
            )
        query = {k: v for k, v in {"dept": dept, "q": q}.items() if v}
        return render(
            request,
            "people.html",
            rows=rows,
            dept=dept,
            q=q,
            total=total,
            page=page,
            pages=pages,
            prev_link=f"/people?{urlencode({**query, 'page': page - 1})}",
            next_link=f"/people?{urlencode({**query, 'page': page + 1})}",
        )

    @app.get("/people/{person_id}")
    def person(request: Request, person_id: int):
        with engine.connect() as conn:
            p = conn.execute(select(people).where(people.c.id == person_id)).mappings().first()
        if p is None:
            raise HTTPException(404, "Person not found")
        return render(request, "person.html", p=p)

    @app.get("/notices")
    def notice_page(request: Request):
        return render(request, "notices.html")

    @app.get("/notices/frame")
    def notice_frame(request: Request):
        with engine.connect() as conn:
            rows = conn.execute(select(notices).order_by(notices.c.pinned.desc(), notices.c.id)).mappings().all()
        return render(request, "frame_list.html", rows=rows)

    @app.get("/notices/frame/new")
    def notice_new(request: Request):
        return render(request, "frame_new.html")

    @app.get("/notices/frame/{notice_id}")
    def notice_view(request: Request, notice_id: int):
        with engine.connect() as conn:
            n = conn.execute(select(notices).where(notices.c.id == notice_id)).mappings().first()
        if n is None:
            raise HTTPException(404, "Notice not found")
        return render(request, "frame_view.html", n=n)

    @app.post("/notices/frame")
    def notice_create(title: str = Form(""), body: str = Form(""), publish: str = Form("")):
        if not title.strip() or not body.strip():
            raise HTTPException(400, "Please enter a title and body")
        with engine.begin() as conn:
            conn.execute(
                insert(notices).values(
                    title=title.strip()[:32],
                    body=body.strip(),
                    status="published" if publish == "1" else "draft",
                    pinned=0,
                    updated_at=now(),
                )
            )
        return back("/notices/frame", "created")

    @app.post("/notices/frame/{notice_id}/{op}")
    def notice_op(notice_id: int, op: str):
        with engine.begin() as conn:
            n = conn.execute(select(notices).where(notices.c.id == notice_id)).mappings().first()
            if n is None:
                raise HTTPException(404, "Notice not found")
            if op == "pin":
                values = {"pinned": 0 if n["pinned"] else 1}
            elif op == "publish":
                values = {"status": "draft" if n["status"] == "published" else "published"}
            else:
                raise HTTPException(404, "Not Found")
            conn.execute(update(notices).where(notices.c.id == notice_id).values(**values, updated_at=now()))
        return back("/notices/frame", "notice")

    @app.get("/settings")
    def settings_page(request: Request):
        with engine.connect() as conn:
            p = load_prefs(conn)
        return render(request, "settings.html", p=p, notify=NOTIFY, languages=LANGUAGES)

    def save_prefs(values: dict[str, str]) -> None:
        with engine.begin() as conn:
            for k, v in values.items():
                conn.execute(update(prefs).where(prefs.c.name == k).values(value=v))

    @app.post("/settings")
    async def save_settings(request: Request):
        form = await request.form()
        values = {k: "on" if form.get(k) == "on" else "off" for k in NOTIFY}
        lang = form.get("language", "")
        if lang not in LANGUAGES:
            raise HTTPException(400, "Invalid language")
        save_prefs({**values, "language": str(lang)})
        return back("/settings", "saved")

    @app.get("/profile")
    def profile_page(request: Request):
        with engine.connect() as conn:
            p = load_prefs(conn)
            me = conn.execute(select(people).where(people.c.name == CURRENT_USER)).mappings().first()
        return render(request, "profile.html", p=p, me=me)

    @app.post("/profile")
    def save_profile(mobile: str = Form(""), desk: str = Form(""), signature: str = Form("")):
        mobile = mobile.strip()
        if not (mobile.isdigit() and len(mobile) == 11):
            raise HTTPException(400, "Mobile number must be 11 digits")
        save_prefs({"mobile": mobile, "desk": desk.strip()[:16], "signature": signature.strip()[:64]})
        return back("/profile", "profile")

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
