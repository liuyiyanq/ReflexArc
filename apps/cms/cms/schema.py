"""数据库表结构。类型只用 MySQL 和 SQLite 都支持的，方便单测用 SQLite。"""

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text

metadata = MetaData()

articles = Table(
    "articles",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("title", String(64), nullable=False),
    Column("category", String(16), nullable=False),
    # 逗号分隔，保持添加顺序
    Column("tags", String(128), nullable=False),
    # draft：草稿，published：已发布
    Column("status", String(16), nullable=False),
    Column("featured", Integer, nullable=False),
    Column("body", Text, nullable=False),
    Column("updated_at", DateTime, nullable=False),
)
