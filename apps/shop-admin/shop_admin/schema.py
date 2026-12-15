"""Database schema. Uses only types supported by both MySQL and SQLite so unit tests can run on SQLite."""

from sqlalchemy import Column, DateTime, Integer, MetaData, Numeric, String, Table

metadata = MetaData()

products = Table(
    "products",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("sku", String(32), nullable=False, unique=True),
    Column("name", String(64), nullable=False),
    Column("category", String(32), nullable=False),
    Column("price", Numeric(10, 2), nullable=False),
    Column("stock", Integer, nullable=False),
    # on: listed, off: unlisted
    Column("status", String(8), nullable=False),
    Column("created_at", DateTime, nullable=False),
)

orders = Table(
    "orders",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("order_no", String(32), nullable=False, unique=True),
    Column("customer", String(32), nullable=False),
    Column("phone", String(20), nullable=False),
    Column("address", String(128), nullable=False),
    # paid: to ship, shipped: shipped, completed: completed, cancelled: cancelled
    Column("status", String(16), nullable=False),
    Column("total", Numeric(10, 2), nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("shipped_at", DateTime, nullable=True),
)

order_items = Table(
    "order_items",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("order_no", String(32), nullable=False, index=True),
    Column("sku", String(32), nullable=False),
    Column("product_name", String(64), nullable=False),
    Column("unit_price", Numeric(10, 2), nullable=False),
    Column("qty", Integer, nullable=False),
)

refunds = Table(
    "refunds",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("refund_no", String(32), nullable=False, unique=True),
    Column("order_no", String(32), nullable=False, index=True),
    Column("item_sku", String(32), nullable=False),
    Column("qty", Integer, nullable=False),
    Column("amount", Numeric(10, 2), nullable=False),
    Column("reason", String(32), nullable=False),
    Column("note", String(255), nullable=False),
    # pending: pending review, approved: approved, rejected: rejected
    Column("status", String(16), nullable=False),
    Column("created_at", DateTime, nullable=False),
    Column("reviewed_at", DateTime, nullable=True),
)

order_notes = Table(
    "order_notes",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("order_no", String(32), nullable=False, index=True),
    Column("content", String(255), nullable=False),
    Column("created_at", DateTime, nullable=False),
)

# Redis fixture bundled in the template schema: envd replays it on Redis reset; the app itself does not read it.
redis_seed = Table(
    "_redis_seed",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("field", String(64), primary_key=True),
    Column("value", String(255), nullable=False),
)
