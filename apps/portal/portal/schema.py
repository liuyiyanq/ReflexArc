"""Database schema. Uses only types supported by both MySQL and SQLite so unit tests can run on SQLite."""

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text

metadata = MetaData()

bookings = Table(
    "bookings",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("room", String(16), nullable=False),
    # YYYY-MM-DD
    Column("day", String(10), nullable=False),
    Column("start_hour", Integer, nullable=False),
    Column("hours", Integer, nullable=False),
    Column("title", String(32), nullable=False),
    Column("owner", String(16), nullable=False),
)

people = Table(
    "people",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("name", String(16), nullable=False),
    Column("dept", String(16), nullable=False),
    Column("title", String(16), nullable=False),
    Column("ext", String(8), nullable=False),
    Column("email", String(64), nullable=False),
)

notices = Table(
    "notices",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String(32), nullable=False),
    Column("body", Text, nullable=False),
    # draft / published
    Column("status", String(16), nullable=False),
    Column("pinned", Integer, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)

visits = Table(
    "visits",
    metadata,
    Column("day", String(10), primary_key=True),
    Column("channel", String(16), primary_key=True),
    Column("pv", Integer, nullable=False),
)

# Current user's notification settings and profile data (key-value pairs)
prefs = Table(
    "prefs",
    metadata,
    Column("name", String(32), primary_key=True),
    Column("value", String(128), nullable=False),
)
