"""Database schema using only types supported by both MySQL and SQLite so unit tests can run on SQLite."""

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text

metadata = MetaData()

tickets = Table(
    "tickets",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String(64), nullable=False),
    Column("requester", String(16), nullable=False),
    Column("category", String(16), nullable=False),
    # low / normal / high / urgent
    Column("priority", String(16), nullable=False),
    # open / in_progress / resolved / closed
    Column("status", String(16), nullable=False),
    # Empty string means unassigned
    Column("assignee", String(16), nullable=False),
    Column("description", Text, nullable=False),
    Column("resolution", Text, nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

comments = Table(
    "comments",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("ticket_id", Integer, nullable=False),
    Column("author", String(16), nullable=False),
    Column("body", Text, nullable=False),
    # 1: internal note, hidden from the requester
    Column("internal", Integer, nullable=False),
    Column("created_at", DateTime, nullable=False),
)

approvals = Table(
    "approvals",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # leave / expense / purchase
    Column("kind", String(16), nullable=False),
    Column("applicant", String(16), nullable=False),
    Column("department", String(16), nullable=False),
    # Amount in CNY for expense/purchase; 0 for leave
    Column("amount", Integer, nullable=False),
    # Leave days; 0 for expense/purchase
    Column("days", Integer, nullable=False),
    Column("reason", String(128), nullable=False),
    # pending / approved / rejected
    Column("status", String(16), nullable=False),
    Column("comment", String(128), nullable=False),
    Column("submitted_at", DateTime, nullable=False),
    Column("decided_at", DateTime, nullable=True),
)

# Tables below support cross-page tasks: Canvas chart, iframe knowledge base, and closed Shadow DOM on-call settings

daily_stats = Table(
    "daily_stats",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # YYYY-MM-DD
    Column("day", String(10), nullable=False),
    Column("category", String(16), nullable=False),
    Column("count", Integer, nullable=False),
)

kb_articles = Table(
    "kb_articles",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String(32), nullable=False),
    Column("body", Text, nullable=False),
    # draft / published
    Column("status", String(16), nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

# 1-7 correspond to Monday through Sunday
duty = Table(
    "duty",
    metadata,
    Column("weekday", Integer, primary_key=True, autoincrement=False),
    Column("agent", String(16), nullable=False),
)

prefs = Table(
    "prefs",
    metadata,
    Column("name", String(32), primary_key=True),
    Column("value", String(16), nullable=False),
)
