"""数据库表结构。类型只用 MySQL 和 SQLite 都支持的，方便单测用 SQLite。"""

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
    # open：待处理，in_progress：处理中，resolved：已解决，closed：已关闭
    Column("status", String(16), nullable=False),
    # 空字符串表示未指派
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
    # 1：内部备注，提交人看不到
    Column("internal", Integer, nullable=False),
    Column("created_at", DateTime, nullable=False),
)

approvals = Table(
    "approvals",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    # leave：请假，expense：报销，purchase：采购
    Column("kind", String(16), nullable=False),
    Column("applicant", String(16), nullable=False),
    Column("department", String(16), nullable=False),
    # 报销、采购的金额（元）；请假为 0
    Column("amount", Integer, nullable=False),
    # 请假天数；报销、采购为 0
    Column("days", Integer, nullable=False),
    Column("reason", String(128), nullable=False),
    # pending / approved / rejected
    Column("status", String(16), nullable=False),
    Column("comment", String(128), nullable=False),
    Column("submitted_at", DateTime, nullable=False),
    Column("decided_at", DateTime, nullable=True),
)
