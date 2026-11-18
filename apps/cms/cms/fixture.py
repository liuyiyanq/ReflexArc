"""固定的文章数据：标题、分类、标签、状态都与任务一一对应，seed 只影响更新时间的先后。"""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from cms.schema import articles, metadata

BASE_TIME = datetime(2026, 4, 20, 9, 0)
CATEGORIES = ["产品更新", "行业动态", "活动", "教程"]

ARTICLES = [
    (
        "春季新品发布说明",
        "产品更新",
        "新品,发布",
        "published",
        1,
        "<p>春季系列共上新 12 款马克杯和保温杯。</p><p>所有新品支持七天无理由退换。</p>",
    ),
    (
        "五一促销活动预告",
        "活动",
        "促销,节日",
        "draft",
        0,
        "<p>五一期间全场满 200 减 30，活动时间为 5 月 1 日至 5 月 5 日。</p>",
    ),
    (
        "如何挑选一口好锅",
        "教程",
        "攻略,厨具,选购",
        "published",
        0,
        "<p>选锅先看材质，再看重量和手柄。</p><p>不粘锅不适合高温空烧。</p>",
    ),
    ("行业观察：家居消费趋势", "行业动态", "趋势", "published", 0, "<p>今年家居消费更看重设计感和收纳效率。</p>"),
    ("会员积分规则调整", "产品更新", "会员", "draft", 0, "<p>自 6 月起，每消费 1 元累计 1 积分。</p>"),
    ("夏季清凉专场", "活动", "促销,夏季", "draft", 0, "<p>夏季清凉专场将于 6 月 18 日开启，凉席和冰垫低至八折。</p>"),
    (
        "收纳技巧十则",
        "教程",
        "收纳,攻略",
        "published",
        1,
        "<p>第一条：按使用频率分区。</p><p>第二条：竖着放比叠着放更省空间。</p>",
    ),
    (
        "门店装修暂停营业通知",
        "产品更新",
        "通知,置顶",
        "published",
        1,
        "<p>徐汇门店将于 4 月 25 日至 4 月 30 日装修，暂停营业。</p>",
    ),
    ("新手泡茶指南", "教程", "茶具", "draft", 0, "<p>绿茶水温 80 度左右，红茶可以用沸水。</p>"),
    ("618 大促招商说明", "活动", "招商", "draft", 0, "<p>报名截止日期为 5 月 20 日，请商家提前准备库存。</p>"),
    ("供应链周报第 15 期", "行业动态", "周报", "published", 0, "<p>本周原材料价格整体平稳，陶瓷类略有上涨。</p>"),
    ("旧版应用停止维护公告", "产品更新", "公告", "published", 0, "<p>旧版应用将于 7 月 1 日停止维护，请尽快升级。</p>"),
]


def generate(seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    rows = []
    for i, (title, category, tags, status, featured, body) in enumerate(ARTICLES, start=1):
        rows.append(
            {
                "id": i,
                "title": title,
                "category": category,
                "tags": tags,
                "status": status,
                "featured": featured,
                "body": body,
                "updated_at": BASE_TIME - timedelta(days=i, minutes=rng.randint(0, 600)),
            }
        )
    return rows


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    with engine.begin() as conn:
        conn.execute(insert(articles), generate(seed))


def table_hashes(engine: Engine) -> dict[str, str]:
    hashes = {}
    with engine.connect() as conn:
        for table in metadata.sorted_tables:
            h = hashlib.sha256()
            for row in conn.execute(select(table).order_by(*table.primary_key.columns)):
                h.update(repr(tuple(v.isoformat() if isinstance(v, datetime) else v for v in row)).encode())
            hashes[table.name] = h.hexdigest()
    return hashes
