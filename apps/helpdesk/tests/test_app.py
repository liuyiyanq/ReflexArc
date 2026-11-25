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
    assert "共 36 条，第 1 / 4 页" in html and "T-1036" in html and "T-1026" not in html
    assert "T-1026" in client.get("/tickets", params={"page": 2}).text
    unassigned_urgent = client.get("/tickets", params={"priority": "urgent", "assignee": "none"}).text
    assert "共 2 条" in unassigned_urgent and "离职员工账号停用" in unassigned_urgent
    assert "共 3 条" in client.get("/tickets", params={"q": "权限", "status": "open"}).text
    page2 = client.get("/tickets", params={"status": "open", "page": 2}).text
    assert "status=open" in page2 and "上一页" in page2


def test_ticket_detail_and_assign(client, db) -> None:
    html = client.get("/tickets/4").text
    assert "VPN 频繁断线" in html and "内部备注" in html and "换了网络也一样会断" in html
    assert client.post("/tickets/1/assign", data={"assignee": "李"}).status_code == 400
    assert "已指派处理人" in client.post("/tickets/1/assign", data={"assignee": "李楠"}).text
    assert ticket(db, 1)["assignee"] == "李楠"
    assert client.post("/tickets/11/assign", data={"assignee": "李楠"}).status_code == 400
    assert client.get("/tickets/99").status_code == 404


def test_status_flow(client, db) -> None:
    assert "请先指派处理人" in client.post("/tickets/1/status", data={"action": "start"}).text
    client.post("/tickets/2/status", data={"action": "start"})
    assert ticket(db, 2)["status"] == "in_progress"
    assert client.post("/tickets/2/status", data={"action": "resolve"}).status_code == 400
    client.post("/tickets/2/status", data={"action": "resolve", "resolution": "更换转接头"})
    assert (ticket(db, 2)["status"], ticket(db, 2)["resolution"]) == ("resolved", "更换转接头")
    client.post("/tickets/2/status", data={"action": "close"})
    client.post("/tickets/2/status", data={"action": "reopen"})
    assert (ticket(db, 2)["status"], ticket(db, 2)["resolution"]) == ("open", "")
    assert client.post("/tickets/2/status", data={"action": "reopen"}).status_code == 400


def test_comments_priority_and_create(client, db) -> None:
    client.post("/tickets/7/comments", data={"body": "已扩容带宽", "internal": "1"})
    with db.connect() as conn:
        c = conn.execute(select(comments).where(comments.c.ticket_id == 7)).mappings().one()
    assert (c["author"], c["internal"]) == ("王磊", 1)
    assert client.post("/tickets/7/comments", data={"body": " "}).status_code == 400
    client.post("/tickets/13/priority", data={"priority": "high"})
    assert ticket(db, 13)["priority"] == "high"
    r = client.post(
        "/tickets",
        data={"title": "投影仪遥控器丢失", "requester": "周涛", "category": "硬件", "priority": "low"},
    )
    assert "工单已创建" in r.text and ticket(db, 37)["status"] == "open"


def test_bulk(client, db) -> None:
    assert client.post("/tickets/bulk", data={"action": "close"}).status_code == 400
    r = client.post("/tickets/bulk", data={"ids": ["1", "6", "11"], "action": "assign", "assignee": "陈静"})
    assert "批量操作已完成" in r.text
    assert [ticket(db, i)["assignee"] for i in (1, 6, 11)] == ["陈静", "陈静", "刘洋"]
    client.post("/tickets/bulk", data={"ids": ["5", "13"], "action": "close", "back": "/tickets?status=open&page=1"})
    assert [ticket(db, i)["status"] for i in (5, 13)] == ["closed", "closed"]


def test_approvals(client, db) -> None:
    html = client.get("/approvals").text
    assert "待我审批（10）" in html and "采购交换机" in html and "技术书籍" not in html
    assert "技术书籍" in client.get("/approvals", params={"tab": "done"}).text
    assert client.post("/approvals/2/decide", data={"decision": "rejected"}).status_code == 400
    client.post("/approvals/2/decide", data={"decision": "rejected", "comment": "缺少发票"})
    client.post("/approvals/1/decide", data={"decision": "approved"})
    with db.connect() as conn:
        rows = conn.execute(select(approvals.c.status, approvals.c.comment).where(approvals.c.id <= 2)).all()
    assert [tuple(r) for r in rows] == [("approved", ""), ("rejected", "缺少发票")]
    assert client.post("/approvals/1/decide", data={"decision": "approved"}).status_code == 400


def test_reset_and_hash(client, db) -> None:
    assert client.post("/__reset").status_code == 404
    assert client.get("/__health").json() == {"ok": True}
    assert len(table_hashes(db)) == 7


def test_stats_kb_duty(client, db) -> None:
    html = client.get("/stats").text
    assert 'id="stats-chart"' in html and '"n": 18' in html
    day = client.get("/stats/2026-05-08").text
    assert "<td>网络</td><td>7</td>" in day and "<td>18</td>" in day
    assert client.get("/stats/2026-04-01").status_code == 404

    assert 'id="kb-frame"' in client.get("/kb").text
    assert "打印机卡纸处理" in client.get("/kb/frame").text
    r = client.post("/kb/frame/2/publish")
    assert r.status_code == 200 and "文章已更新" in r.text
    r = client.post("/kb/frame", data={"title": "VPN 断线排查", "body": "联系人：刘洋", "publish": "1"})
    assert "文章已创建" in r.text
    assert client.post("/kb/frame", data={"title": " "}).status_code == 400
    with db.connect() as conn:
        assert dict(conn.execute(select(kb_articles.c.title, kb_articles.c.status)).all()) == {
            "VPN 连接指南": "published",
            "打印机卡纸处理": "published",
            "新员工账号开通流程": "published",
            "密码重置说明": "published",
            "共享盘权限申请": "draft",
            "VPN 断线排查": "published",
        }

    assert '<hd-select name="day2" value="李楠"' in client.get("/duty").text
    form = {f"day{i}": a for i, a in enumerate(["李娜", "李楠", "陈静", "刘洋", "张伟", "张伟", "王磊"], start=1)}
    r = client.post("/duty", data={**form, "auto_assign": "on", "sms_remind": "on"})
    assert "值班设置已保存" in r.text
    assert client.post("/duty", data={**form, "day3": "路人"}).status_code == 400
    with db.connect() as conn:
        assert conn.execute(select(duty.c.agent).where(duty.c.weekday == 5)).scalar_one() == "张伟"
        assert dict(conn.execute(select(prefs.c.name, prefs.c.value)).all()) == {
            "auto_assign": "on",
            "sms_remind": "on",
        }
