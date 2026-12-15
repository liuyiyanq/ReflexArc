import pytest
from fastapi.testclient import TestClient
from portal.app import create_app
from portal.fixture import build_template, table_hashes
from portal.schema import bookings, notices, prefs
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

TOKEN = "t"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    build_template(engine, 20260608)
    return engine


@pytest.fixture
def client(db):
    c = TestClient(create_app(db, reset_token=TOKEN))
    c.post("/__reset", params={"now": "2026-06-08T09:00:00"}, headers={"X-Reset-Token": TOKEN})
    return c


def query(db, stmt):
    with db.connect() as conn:
        return conn.execute(stmt).all()


def test_home_and_visits(client) -> None:
    html = client.get("/").text
    assert '"pv": 3000' in html and "Office Fire Drill Notice" in html and "15:00 Room C Client Call" in html
    assert "1130" in client.get("/visits/2026-06-05").text
    assert client.get("/visits/2026-07-01").status_code == 404


def test_rooms_grid_and_booking(client, db) -> None:
    html = client.get("/rooms").text
    assert "Jun 8 (Mon)" in html and 'colspan="2"' in html and "Book Room B 15:00" in html
    assert "Book Room D 15:00" in client.get("/rooms", params={"day": "2026-06-09"}).text
    form = {"room": "Room A", "day": "2026-06-09", "hour": 11, "hours": 2, "title": "Conflict"}
    assert client.post("/rooms/book", data=form).status_code == 409
    assert client.post("/rooms/book", data={**form, "hour": 17}).status_code == 400
    assert client.post("/rooms/book", data={**form, "title": " "}).status_code == 400
    assert "Booking confirmed" in client.post("/rooms/book", data={**form, "hour": 16}).text
    got = query(db, select(bookings.c.hours, bookings.c.owner).where(bookings.c.title == "Conflict"))
    assert [tuple(r) for r in got] == [(2, "Claire Lin")]


def test_cancel_only_own(client, db) -> None:
    assert client.post("/bookings/1/cancel").status_code == 403
    assert "Booking cancelled" in client.post("/bookings/13/cancel").text
    assert query(db, select(bookings).where(bookings.c.id == 13)) == []


def test_people(client) -> None:
    html = client.get("/people").text
    assert "24 people, page 1 / 3" in html and "Mark Turner" in html and "Owen Clark" not in html
    assert "7 people" in client.get("/people", params={"dept": "Engineering"}).text
    two = client.get("/people", params={"q": "Hannah Brooks"}).text
    assert "2 people" in two and "UI Designer" in two and "Marketing Staff" in two
    assert "8202" in client.get("/people/8").text


def test_notices_frame(client, db) -> None:
    assert 'src="/notices/frame"' in client.get("/notices").text
    html = client.get("/notices/frame").text
    assert html.index("Office Fire Drill Notice") < html.index("Dragon Boat Holiday Schedule")
    client.post("/notices/frame/1/pin")
    client.post("/notices/frame/4/publish")
    client.post("/notices/frame/3/publish")
    got = query(db, select(notices.c.id, notices.c.pinned, notices.c.status).where(notices.c.id.in_([1, 3, 4])))
    assert [tuple(r) for r in got] == [(1, 1, "published"), (3, 0, "draft"), (4, 0, "published")]
    assert client.post("/notices/frame", data={"title": "x", "body": ""}).status_code == 400
    created = client.post(
        "/notices/frame", data={"title": "AC Cleaning", "body": "Cleaning on Saturday", "publish": "1"}
    )
    assert "Notice created" in created.text
    assert "level B2" in client.get("/notices/frame/5").text


def test_settings_and_profile(client, db) -> None:
    assert '<portal-switch name="sms_notify" value="off">' in client.get("/settings").text
    form = {"email_notify": "off", "sms_notify": "on", "app_notify": "on", "weekly_digest": "on", "language": "English"}
    assert "Settings saved" in client.post("/settings", data=form).text
    assert client.post("/settings", data={**form, "language": "French"}).status_code == 400
    assert client.post("/profile", data={"mobile": "123", "desk": "", "signature": ""}).status_code == 400
    client.post("/profile", data={"mobile": "13800001234", "desk": "3F-021", "signature": "Hello"})
    got = dict(query(db, select(prefs.c.name, prefs.c.value)))
    assert (got["email_notify"], got["sms_notify"], got["language"], got["desk"]) == ("off", "on", "English", "3F-021")


def test_reset_and_hash(client, db) -> None:
    assert client.post("/__reset").status_code == 404
    assert client.get("/__health").json() == {"ok": True}
    assert len(table_hashes(db)) == 5
