import json
import re

import pytest
from dashboard.app import create_app
from dashboard.fixture import MONTHS, build_template, generate, table_hashes
from dashboard.schema import alerts, annotations, monthly, regions
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

TOKEN = "t"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    build_template(engine, 20260331)
    return engine


@pytest.fixture
def client(db):
    c = TestClient(create_app(db, reset_token=TOKEN))
    c.post("/__reset", params={"now": "2026-03-31T18:00:00"}, headers={"X-Reset-Token": TOKEN})
    return c


def chart_data(html: str):
    return json.loads(re.search(r"Charts\.\w+\(document\.getElementById\('chart'\), (.*)\);</script>", html).group(1))


def one(db, stmt):
    with db.connect() as conn:
        return conn.execute(stmt).first()


def test_fixture_deterministic_and_unique() -> None:
    a, b = generate(20260331), generate(20260331)
    assert a == b
    revs = [m["revenue"] for m in a["monthly"]]
    assert len(set(revs)) == 12 and [m["month"] for m in a["monthly"]] == MONTHS
    e1, e2 = create_engine("sqlite://"), create_engine("sqlite://")
    build_template(e1, 1)
    build_template(e2, 1)
    assert table_hashes(e1) == table_hashes(e2)


def test_pages_render_chart_data(client) -> None:
    bars = chart_data(client.get("/").text)
    assert [b["month"] for b in bars] == MONTHS
    assert [b["month"] for b in bars if b["anomaly"]] == ["2025-08"]
    day = chart_data(client.get("/month/2026-01").text)
    assert len(day["days"]) == 31 and day["notes"] == ["2026-01-01"]
    pie = chart_data(client.get("/regions").text)
    assert pie[0]["name"] == "East" and pie[0]["key"] == 1 and round(sum(p["share"] for p in pie)) == 100
    rules = chart_data(client.get("/alerts").text)
    assert [r["step"] for r in rules if r["name"] == "Daily Revenue Floor"] == [100]
    assert client.get("/month/2024-01").status_code == 404


def test_writes(client, db) -> None:
    assert "Marked as anomaly month" in client.post("/month/2025-11/anomaly", data={"value": 1}).text
    assert one(db, select(monthly.c.anomaly).where(monthly.c.month == "2025-11"))[0] == 1
    client.post("/annotations", data={"day": "2026-01-15", "content": "Spring Festival Sale"})
    row = one(db, select(annotations.c.content, annotations.c.created_at).where(annotations.c.day == "2026-01-15"))
    assert row[0] == "Spring Festival Sale" and row[1].isoformat() == "2026-03-31T18:00:00"
    assert client.post("/annotations", data={"day": "2027-01-01", "content": "x"}).status_code == 404
    note_id = one(db, select(annotations.c.id).where(annotations.c.content == "New Year"))[0]
    assert "Annotation deleted" in client.post(f"/annotations/{note_id}/delete").text
    client.post("/regions/South/key", data={"value": 1})
    assert one(db, select(regions.c.key_region).where(regions.c.name == "South"))[0] == 1
    client.post("/alerts/2", data={"enabled": 1})
    client.post("/alerts/3", data={"delta": 1})
    client.post("/alerts/1", data={"delta": -1})
    rows = {r.id: (r.enabled, r.threshold) for r in db.connect().execute(select(alerts))}
    assert rows[2] == (1, 30) and rows[3] == (1, 5100) and rows[1] == (1, 4)


def test_reset_token(db) -> None:
    c = TestClient(create_app(db, reset_token=TOKEN))
    assert c.post("/__reset").status_code == 404
    assert c.post("/__reset", headers={"X-Reset-Token": TOKEN}).status_code == 200
    assert c.get("/__health").json() == {"ok": True}


def test_report(client) -> None:
    html = client.get("/report").text
    assert html.count("<tr>") == 1 + 12 + 1 + 6
    assert "<td>2025-08</td>" in html and "Anomaly" in html and "<td>East</td>" in html
