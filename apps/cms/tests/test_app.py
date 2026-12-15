import pytest
from cms.app import clean_body, clean_tags, create_app
from cms.fixture import build_template, table_hashes
from cms.schema import articles
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.pool import StaticPool

TOKEN = "t"


@pytest.fixture
def db():
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    build_template(engine, 20260420)
    return engine


@pytest.fixture
def client(db):
    c = TestClient(create_app(db, reset_token=TOKEN))
    c.post("/__reset", params={"now": "2026-04-20T09:00:00"}, headers={"X-Reset-Token": TOKEN})
    return c


def row(db, article_id):
    with db.connect() as conn:
        return conn.execute(select(articles).where(articles.c.id == article_id)).mappings().first()


FORM = {
    "title": "New Title",
    "category": "Tutorials",
    "tags": "guide, cookware,guide",
    "status": "published",
    "featured": "1",
    "body": "<p>First paragraph</p><div>Second paragraph</div><script>x</script><hr>",
}


def test_list_and_edit_pages(client) -> None:
    html = client.get("/").text
    assert html.count("<tr>") == 13 and "May Day Sale Preview" in html
    assert client.get("/", params={"status": "draft"}).text.count("<tr>") == 6
    edit = client.get("/articles/2/edit").text
    assert '<cms-tags name="tags" value="promo,holiday">' in edit and 'src="/articles/2/body"' in edit
    assert "30 CNY off orders over 200 CNY" in client.get("/articles/2/body").text
    assert client.get("/articles/new/body").status_code == 200
    assert client.get("/articles/99/edit").status_code == 404


def test_save_and_create(client, db) -> None:
    assert "Article saved" in client.post("/articles/3", data=FORM).text
    r = row(db, 3)
    assert (r["title"], r["category"], r["tags"], r["status"], r["featured"]) == (
        "New Title",
        "Tutorials",
        "guide,cookware",
        "published",
        1,
    )
    assert r["body"] == "<p>First paragraph</p><p>Second paragraph</p>x<hr>"
    assert r["updated_at"].isoformat() == "2026-04-20T09:00:00"
    assert client.post("/articles/3", data=FORM | {"category": "Other"}).status_code == 400
    assert client.post("/articles/3", data=FORM | {"title": " "}).status_code == 400
    assert "Article created" in client.post("/articles", data=FORM | {"status": "draft", "featured": "0"}).text
    assert row(db, 13)["status"] == "draft"
    assert "Article deleted" in client.post("/articles/13/delete").text
    assert row(db, 13) is None


@pytest.mark.parametrize(
    "raw, want",
    [
        ("<p>a</p><DIV>b</DIV>", "<p>a</p><p>b</p>"),
        ('<p onclick="x">a</p>', "<p>a</p>"),
        ("<b>x</b><br>", "<b>x</b><br>"),
    ],
)
def test_clean_body(raw, want) -> None:
    assert clean_body(raw) == want


def test_clean_tags() -> None:
    assert clean_tags("new\uff0cpromo, new,,") == "new,promo"


def test_fixture_hash_stable() -> None:
    a, b = create_engine("sqlite://"), create_engine("sqlite://")
    build_template(a, 1)
    build_template(b, 1)
    assert table_hashes(a) == table_hashes(b)


def test_reset_token(db) -> None:
    c = TestClient(create_app(db, reset_token=TOKEN))
    assert c.post("/__reset").status_code == 404
