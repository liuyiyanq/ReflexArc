"""Fixed article dataset: titles, categories, tags, and statuses map 1-to-1 to tasks.

The seed only affects updated_at ordering.
"""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from cms.schema import articles, metadata

BASE_TIME = datetime(2026, 4, 20, 9, 0)
CATEGORIES = ["Product Updates", "Industry News", "Events", "Tutorials"]

ARTICLES = [
    (
        "Spring New Arrivals Announcement",
        "Product Updates",
        "new,launch",
        "published",
        1,
        (
            "<p>The spring collection introduces 12 new mugs and insulated tumblers.</p>"
            "<p>All new arrivals support 7-day no-questions-asked returns and exchanges.</p>"
        ),
    ),
    (
        "May Day Sale Preview",
        "Events",
        "promo,holiday",
        "draft",
        0,
        "<p>Enjoy 30 CNY off orders over 200 CNY storewide during the May Day holiday, from May 1 to May 5.</p>",
    ),
    (
        "How to Choose a Good Pan",
        "Tutorials",
        "guide,cookware,buying",
        "published",
        0,
        (
            "<p>When choosing a pan, check the material first, then the weight and handle.</p>"
            "<p>Non-stick pans should not be dry-heated at high temperatures.</p>"
        ),
    ),
    (
        "Industry Watch: Home Consumption Trends",
        "Industry News",
        "trends",
        "published",
        0,
        "<p>This year, home goods shoppers value thoughtful design and storage efficiency more than ever.</p>",
    ),
    (
        "Loyalty Points Policy Update",
        "Product Updates",
        "membership",
        "draft",
        0,
        "<p>Starting in June, earn 1 point for every 1 CNY spent.</p>",
    ),
    (
        "Summer Cooling Sale",
        "Events",
        "promo,summer",
        "draft",
        0,
        "<p>The Summer Cooling Sale starts on June 18, with cooling mats and gel pads up to 20% off.</p>",
    ),
    (
        "Ten Storage Tips",
        "Tutorials",
        "storage,guide",
        "published",
        1,
        (
            "<p>Tip 1: Group items by frequency of use.</p>"
            "<p>Tip 2: Storing items upright saves more space than stacking them.</p>"
        ),
    ),
    (
        "Store Renovation Closure Notice",
        "Product Updates",
        "notice,pinned",
        "published",
        1,
        "<p>Our Xuhui store will be closed for renovation from April 25 to April 30.</p>",
    ),
    (
        "Beginner Tea Brewing Guide",
        "Tutorials",
        "teaware",
        "draft",
        0,
        "<p>Brew green tea at around 80°C, and use boiling water for black tea.</p>",
    ),
    (
        "618 Sale Merchant Recruitment Guide",
        "Events",
        "merchants",
        "draft",
        0,
        "<p>The registration deadline is May 20. Please prepare inventory in advance.</p>",
    ),
    (
        "Supply Chain Weekly Issue 15",
        "Industry News",
        "weekly",
        "published",
        0,
        "<p>Raw material prices remained generally stable this week, with a slight increase in ceramics.</p>",
    ),
    (
        "Legacy App End-of-Support Notice",
        "Product Updates",
        "announcement",
        "published",
        0,
        "<p>Support for the legacy app will end on July 1. Please upgrade as soon as possible.</p>",
    ),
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
