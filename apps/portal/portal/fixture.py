"""固定的门户数据：会议室预订、通讯录、公告、上周访问量和当前用户的设置。seed 只影响公告更新时间的分钟数。"""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from portal.schema import bookings, metadata, notices, people, prefs, visits

BASE_TIME = datetime(2026, 6, 8, 9, 0)
CURRENT_USER = "林晓"
ROOMS = ["A 会议室", "B 会议室", "C 会议室", "D 会议室"]
DAYS = ["2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"]
FIRST_HOUR, LAST_HOUR = 9, 18
DEPTS = ["研发部", "市场部", "财务部", "人事部", "行政部", "销售部"]
CHANNELS = ["直接访问", "搜索引擎", "外部链接"]

# 会议室、日期、开始小时、时长、主题、预订人
BOOKINGS = [
    ("A 会议室", "2026-06-08", 9, 1, "晨会", "张强"),
    ("A 会议室", "2026-06-08", 14, 2, "季度复盘", "王芳"),
    ("B 会议室", "2026-06-08", 10, 1, "面试", "刘婷"),
    ("C 会议室", "2026-06-08", 15, 1, "客户沟通", CURRENT_USER),
    ("D 会议室", "2026-06-08", 15, 1, "方案讨论", "陈刚"),
    ("A 会议室", "2026-06-09", 10, 2, "产品评审", "陈刚"),
    ("A 会议室", "2026-06-09", 15, 1, "预算讨论", "钱峰"),
    ("B 会议室", "2026-06-09", 9, 1, "部门例会", CURRENT_USER),
    ("B 会议室", "2026-06-09", 15, 1, "培训", "刘婷"),
    ("C 会议室", "2026-06-09", 15, 2, "技术分享", "赵磊"),
    ("D 会议室", "2026-06-09", 13, 1, "供应商来访", "孙丽"),
    ("A 会议室", "2026-06-10", 9, 2, "需求评审", "陈刚"),
    ("B 会议室", "2026-06-10", 10, 1, "访客接待", CURRENT_USER),
    ("C 会议室", "2026-06-10", 14, 1, "招聘会议", "刘婷"),
    ("D 会议室", "2026-06-10", 10, 1, "设计周会", "周敏"),
    ("D 会议室", "2026-06-10", 16, 1, "周报整理", CURRENT_USER),
    ("A 会议室", "2026-06-11", 10, 1, "需求评审", CURRENT_USER),
    ("B 会议室", "2026-06-11", 14, 2, "合同评审", "钱峰"),
    ("C 会议室", "2026-06-11", 9, 1, "晨会", "张强"),
    ("D 会议室", "2026-06-11", 10, 2, "设计评审", "周敏"),
    ("A 会议室", "2026-06-12", 14, 1, "周会", "张强"),
    ("B 会议室", "2026-06-12", 14, 1, "面试", "刘婷"),
    ("C 会议室", "2026-06-12", 10, 1, "客户沟通", CURRENT_USER),
    ("D 会议室", "2026-06-12", 9, 1, "晨会", "张强"),
    ("D 会议室", "2026-06-12", 14, 1, "供应商来访", "孙丽"),
]

# 姓名、部门、职位、分机；研发部和市场部各有一位周敏
PEOPLE = [
    ("陈刚", "研发部", "研发经理", "8101"),
    ("赵磊", "研发部", "后端工程师", "8102"),
    ("周敏", "研发部", "UI 设计师", "8103"),
    ("吴昊", "研发部", "前端工程师", "8104"),
    ("郑爽", "研发部", "测试工程师", "8105"),
    ("冯宇", "研发部", "后端工程师", "8106"),
    ("王芳", "市场部", "市场经理", "8201"),
    ("周敏", "市场部", "市场专员", "8202"),
    ("何静", "市场部", "品牌策划", "8203"),
    ("钱峰", "财务部", "财务经理", "8301"),
    ("蒋丽", "财务部", "会计", "8302"),
    ("韩冰", "财务部", "出纳", "8303"),
    ("刘婷", "人事部", "人事经理", "8401"),
    ("许晴", "人事部", "招聘专员", "8402"),
    ("孙丽", "行政部", "行政经理", "8501"),
    ("林晓", "行政部", "行政专员", "8502"),
    ("张强", "销售部", "销售经理", "8601"),
    ("杨洋", "销售部", "销售代表", "8602"),
    ("马超", "销售部", "销售代表", "8603"),
    ("朱琳", "销售部", "客户经理", "8604"),
    ("胡军", "研发部", "运维工程师", "8107"),
    ("郭婷", "市场部", "新媒体运营", "8204"),
    ("宋雨", "销售部", "销售代表", "8605"),
    ("唐敏", "人事部", "培训专员", "8403"),
]

# 标题、正文、状态、是否置顶
NOTICES = [
    ("端午节放假安排", "6 月 19 日至 6 月 21 日放假，共 3 天，6 月 22 日正常上班。", "published", 0),
    ("办公区消防演练通知", "6 月 10 日下午 3 点进行消防演练，请提前保存工作。", "published", 1),
    ("新版报销流程上线", "6 月起报销统一走线上流程，纸质单据不再受理。", "published", 0),
    ("食堂菜单调整", "下周起食堂午餐增加两种套餐。", "draft", 0),
    ("停车场施工通知", "6 月 15 日起地下停车场 B2 层施工，为期两周。", "draft", 0),
    ("年中团建报名", "报名截止 6 月 13 日，请到行政部登记。", "published", 0),
    ("网络升级维护", "6 月 13 日晚 22 点至 24 点进行网络维护，期间无法访问内网。", "published", 1),
]

# 上周每天各渠道的访问量：直接访问、搜索引擎、外部链接
VISITS = {
    "2026-06-01": (1200, 860, 340),
    "2026-06-02": (1350, 920, 310),
    "2026-06-03": (1280, 1010, 420),
    "2026-06-04": (1500, 980, 390),
    "2026-06-05": (1420, 1130, 450),
    "2026-06-06": (900, 640, 260),
    "2026-06-07": (820, 590, 230),
}

PREFS = {
    "email_notify": "on",
    "sms_notify": "off",
    "app_notify": "on",
    "weekly_digest": "on",
    "language": "简体中文",
    "mobile": "13900000000",
    "desk": "2F-015",
    "signature": "",
}


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    return {
        "bookings": [
            {"id": i, "room": r, "day": d, "start_hour": h, "hours": n, "title": t, "owner": o}
            for i, (r, d, h, n, t, o) in enumerate(BOOKINGS, start=1)
        ],
        "people": [
            {"id": i, "name": n, "dept": d, "title": t, "ext": e, "email": f"user{i:02d}@example.com"}
            for i, (n, d, t, e) in enumerate(PEOPLE, start=1)
        ],
        "notices": [
            {
                "id": i,
                "title": t,
                "body": b,
                "status": s,
                "pinned": p,
                "updated_at": BASE_TIME - timedelta(days=len(NOTICES) - i, minutes=rng.randint(0, 300)),
            }
            for i, (t, b, s, p) in enumerate(NOTICES, start=1)
        ],
        "visits": [
            {"day": day, "channel": c, "pv": pv}
            for day, nums in VISITS.items()
            for c, pv in zip(CHANNELS, nums, strict=True)
        ],
        "prefs": [{"name": k, "value": v} for k, v in PREFS.items()],
    }


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    with engine.begin() as conn:
        for table in (bookings, people, notices, visits, prefs):
            conn.execute(insert(table), data[table.name])


def table_hashes(engine: Engine) -> dict[str, str]:
    hashes = {}
    with engine.connect() as conn:
        for table in metadata.sorted_tables:
            h = hashlib.sha256()
            for row in conn.execute(select(table).order_by(*table.primary_key.columns)):
                h.update(repr(tuple(v.isoformat() if isinstance(v, datetime) else v for v in row)).encode())
            hashes[table.name] = h.hexdigest()
    return hashes
