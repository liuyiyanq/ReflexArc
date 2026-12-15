import pytest
from fastapi.testclient import TestClient
from helpdesk.app import create_app
from helpdesk.fixture import build_template, table_hashes
from helpdesk.schema import approvals, comments, duty, kb_articles, prefs, tickets
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

TOKEN = "t"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    build_template(engine, 20260512)
    return engine


@pytest.fixture
def client(db):
    c = TestClient(create_app(db, reset_token=TOKEN))
    c.post("/__reset", params={"now": "2026-05-12T09:00:00"}, headers={"X-Reset-Token": TOKEN})
    return c


def ticket(db, ticket_id):
    with db.connect() as conn:
        return conn.execute(select(tickets).where(tickets.c.id == ticket_id)).mappings().first()


def test_list_filters_and_paging(client) -> None:
    html = client.get("/tickets").text
    assert "36 total, page 1 / 4" in html and "T-1036" in html and "T-1026" not in html
    assert "T-1026" in client.get("/tickets", params={"page": 2}).text
    unassigned_urgent = client.get("/tickets", params={"priority": "urgent", "assignee": "none"}).text
    assert "2 total" in unassigned_urgent and "Disable departing employee accounts" in unassigned_urgent
    assert "3 total" in client.get("/tickets", params={"q": "access", "status": "open"}).text
    page2 = client.get("/tickets", params={"status": "open", "page": 2}).text
    assert "status=open" in page2 and "Previous" in page2


def test_ticket_detail_and_assign(client, db) -> None:
    html = client.get("/tickets/4").text
    assert "Frequent VPN disconnections" in html and "Internal Note" in html and "switching networks" in html
    assert client.post("/tickets/1/assign", data={"assignee": "Park"}).status_code == 400
    assert "Assignee updated" in client.post("/tickets/1/assign", data={"assignee": "Ellen Park"}).text
    assert ticket(db, 1)["assignee"] == "Ellen Park"
    assert client.post("/tickets/11/assign", data={"assignee": "Ellen Park"}).status_code == 400
    assert client.get("/tickets/99").status_code == 404


def test_status_flow(client, db) -> None:
    assert "Please assign an agent first" in client.post("/tickets/1/status", data={"action": "start"}).text
    client.post("/tickets/2/status", data={"action": "start"})
    assert ticket(db, 2)["status"] == "in_progress"
    assert client.post("/tickets/2/status", data={"action": "resolve"}).status_code == 400
    client.post("/tickets/2/status", data={"action": "resolve", "resolution": "Replaced adapter"})
    assert (ticket(db, 2)["status"], ticket(db, 2)["resolution"]) == ("resolved", "Replaced adapter")
    client.post("/tickets/2/status", data={"action": "close"})
    client.post("/tickets/2/status", data={"action": "reopen"})
    assert (ticket(db, 2)["status"], ticket(db, 2)["resolution"]) == ("open", "")
    assert client.post("/tickets/2/status", data={"action": "reopen"}).status_code == 400


def test_comments_priority_and_create(client, db) -> None:
    client.post("/tickets/7/comments", data={"body": "Expanded bandwidth", "internal": "1"})
    with db.connect() as conn:
        c = conn.execute(select(comments).where(comments.c.ticket_id == 7)).mappings().one()
    assert (c["author"], c["internal"]) == ("Marcus Cole", 1)
    assert client.post("/tickets/7/comments", data={"body": " "}).status_code == 400
    client.post("/tickets/13/priority", data={"priority": "high"})
    assert ticket(db, 13)["priority"] == "high"
    r = client.post(
        "/tickets",
        data={"title": "Projector remote missing", "requester": "Tom Zhou", "category": "Hardware", "priority": "low"},
    )
    assert "Ticket created" in r.text and ticket(db, 37)["status"] == "open"


def test_bulk(client, db) -> None:
    assert client.post("/tickets/bulk", data={"action": "close"}).status_code == 400
    r = client.post("/tickets/bulk", data={"ids": ["1", "6", "11"], "action": "assign", "assignee": "Claire Lin"})
    assert "Bulk action completed" in r.text
    assert [ticket(db, i)["assignee"] for i in (1, 6, 11)] == ["Claire Lin", "Claire Lin", "Owen Brooks"]
    client.post("/tickets/bulk", data={"ids": ["5", "13"], "action": "close", "back": "/tickets?status=open&page=1"})
    assert [ticket(db, i)["status"] for i in (5, 13)] == ["closed", "closed"]


def test_approvals(client, db) -> None:
    html = client.get("/approvals").text
    assert "Pending (10)" in html and "Purchase network switch" in html and "Technical books" not in html
    assert "Technical books" in client.get("/approvals", params={"tab": "done"}).text
    assert client.post("/approvals/2/decide", data={"decision": "rejected"}).status_code == 400
    client.post("/approvals/2/decide", data={"decision": "rejected", "comment": "Missing receipt"})
    client.post("/approvals/1/decide", data={"decision": "approved"})
    with db.connect() as conn:
        rows = conn.execute(select(approvals.c.status, approvals.c.comment).where(approvals.c.id <= 2)).all()
    assert [tuple(r) for r in rows] == [("approved", ""), ("rejected", "Missing receipt")]
    assert client.post("/approvals/1/decide", data={"decision": "approved"}).status_code == 400


def test_reset_and_hash(client, db) -> None:
    assert client.post("/__reset").status_code == 404
    assert client.get("/__health").json() == {"ok": True}
    assert len(table_hashes(db)) == 7


def test_stats_kb_duty(client, db) -> None:
    html = client.get("/stats").text
    assert 'id="stats-chart"' in html and '"n": 18' in html
    day = client.get("/stats/2026-05-08").text
    assert "<td>Network</td><td>7</td>" in day and "<td>18</td>" in day
    assert client.get("/stats/2026-04-01").status_code == 404

    assert 'id="kb-frame"' in client.get("/kb").text
    assert "Clearing Printer Paper Jams" in client.get("/kb/frame").text
    r = client.post("/kb/frame/2/publish")
    assert r.status_code == 200 and "Article updated" in r.text
    r = client.post(
        "/kb/frame",
        data={"title": "VPN Disconnect Troubleshooting", "body": "Contact: Owen Brooks", "publish": "1"},
    )
    assert "Article created" in r.text
    assert client.post("/kb/frame", data={"title": " "}).status_code == 400
    with db.connect() as conn:
        assert dict(conn.execute(select(kb_articles.c.title, kb_articles.c.status)).all()) == {
            "VPN Connection Guide": "published",
            "Clearing Printer Paper Jams": "published",
            "New Hire Account Setup": "published",
            "Password Reset Guide": "published",
            "Shared Drive Access Request": "draft",
            "VPN Disconnect Troubleshooting": "published",
        }

    assert '<hd-select name="day2" value="Ellen Park"' in client.get("/duty").text
    form = {
        f"day{i}": a
        for i, a in enumerate(
            ["Elena Park", "Ellen Park", "Claire Lin", "Owen Brooks", "Daniel Reed", "Daniel Reed", "Marcus Cole"],
            start=1,
        )
    }
    r = client.post("/duty", data={**form, "auto_assign": "on", "sms_remind": "on"})
    assert "On-call settings saved" in r.text
    assert client.post("/duty", data={**form, "day3": "Stranger"}).status_code == 400
    with db.connect() as conn:
        assert conn.execute(select(duty.c.agent).where(duty.c.weekday == 5)).scalar_one() == "Daniel Reed"
        assert dict(conn.execute(select(prefs.c.name, prefs.c.value)).all()) == {
            "auto_assign": "on",
            "sms_remind": "on",
        }
