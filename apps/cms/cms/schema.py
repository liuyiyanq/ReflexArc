"""Database schema. Uses only column types supported by both MySQL and SQLite so unit tests can run on SQLite."""

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text

metadata = MetaData()

articles = Table(
    "articles",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String(64), nullable=False),
    Column("category", String(16), nullable=False),
    # Comma-separated, preserving insertion order
    Column("tags", String(128), nullable=False),
    # draft: draft, published: published
    Column("status", String(16), nullable=False),
    Column("featured", Integer, nullable=False),
    Column("body", Text, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)
