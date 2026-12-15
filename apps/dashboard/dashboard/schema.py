"""Database schema. Uses only column types supported by both MySQL and SQLite so unit tests can use SQLite."""

from sqlalchemy import Column, Date, DateTime, Integer, MetaData, Numeric, String, Table

metadata = MetaData()

monthly = Table(
    "monthly",
    metadata,
    Column("month", String(7), primary_key=True),
    Column("revenue", Numeric(12, 2), nullable=False),
    Column("orders", Integer, nullable=False),
    Column("refunds", Integer, nullable=False),
    # 1 indicates a month manually marked as an anomaly
    Column("anomaly", Integer, nullable=False),
)

daily = Table(
    "daily",
    metadata,
    Column("day", Date, primary_key=True),
    Column("month", String(7), nullable=False, index=True),
    Column("revenue", Numeric(12, 2), nullable=False),
    Column("orders", Integer, nullable=False),
)

regions = Table(
    "regions",
    metadata,
    Column("name", String(16), primary_key=True),
    Column("revenue", Numeric(12, 2), nullable=False),
    # 1 indicates a key region
    Column("key_region", Integer, nullable=False),
)

alerts = Table(
    "alerts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(32), nullable=False),
    Column("metric", String(32), nullable=False),
    Column("threshold", Integer, nullable=False),
    Column("enabled", Integer, nullable=False),
)

annotations = Table(
    "annotations",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("day", Date, nullable=False, index=True),
    Column("content", String(100), nullable=False),
    Column("created_at", DateTime, nullable=False),
)
