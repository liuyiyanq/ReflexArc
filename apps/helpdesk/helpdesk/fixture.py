"""固定的工单、评论和审批数据：内容与任务一一对应，seed 只影响时间的分钟数。"""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from helpdesk.schema import approvals, comments, daily_stats, duty, kb_articles, metadata, prefs, tickets

BASE_TIME = datetime(2026, 5, 12, 9, 0)
CURRENT_USER = "王磊"
# 名字相近的处理人放在一起，指派时要看清楚
AGENTS = ["王磊", "李娜", "李楠", "张伟", "张薇", "刘洋", "陈静"]
CATEGORIES = ["账号", "网络", "硬件", "软件", "权限"]

# 标题、提交人、分类、优先级、状态、处理人、描述
TICKETS = [
    ("邮箱无法登录", "孙悦", "账号", "high", "open", "", "早上开始登录邮箱提示密码错误，确认密码没改过。"),
    ("会议室投影仪没有信号", "周涛", "硬件", "normal", "open", "张伟", "三楼大会议室投影仪接 HDMI 后无信号。"),
    ("申请开通财务系统权限", "吴倩", "权限", "normal", "in_progress", "李娜", "新入职财务，需要报销审核权限。"),
    ("VPN 频繁断线", "郑凯", "网络", "high", "in_progress", "刘洋", "居家办公时 VPN 每十分钟断一次。"),
    ("打印机卡纸", "冯雪", "硬件", "low", "resolved", "张伟", "二楼打印机持续卡纸。"),
    ("新电脑需要安装设计软件", "陈晨", "软件", "normal", "open", "", "新领的电脑需要安装设计软件和字体包。"),
    ("共享盘访问很慢", "杨帆", "网络", "normal", "open", "刘洋", "打开共享盘里的文件要等半分钟以上。"),
    ("离职员工账号停用", "人事部", "账号", "urgent", "open", "", "销售部赵强今日离职，请停用其所有账号。"),
    ("显示器闪屏", "黄磊", "硬件", "normal", "in_progress", "张薇", "外接显示器偶尔闪黑屏。"),
    ("报表系统导出报错", "林静", "软件", "high", "open", "李楠", "导出月度报表时提示内部错误。"),
    ("访客 Wi-Fi 密码更新", "行政部", "网络", "low", "closed", "刘洋", "每月例行更新访客 Wi-Fi 密码。"),
    ("申请测试服务器登录权限", "何俊", "权限", "normal", "open", "", "新项目需要测试服务器的只读登录权限。"),
    ("键盘按键失灵", "罗敏", "硬件", "low", "open", "", "键盘的 E 键经常按不出来。"),
    ("客户管理系统打不开", "高翔", "软件", "urgent", "in_progress", "李娜", "整个销售部都打不开客户管理系统。"),
    ("手机无法收取企业邮件", "梁爽", "账号", "normal", "resolved", "李楠", "手机邮件客户端一直提示验证失败。"),
    ("会议室电话无声音", "宋佳", "硬件", "normal", "open", "张薇", "五楼小会议室的会议电话听不到对方声音。"),
    ("申请代码仓库写权限", "唐亮", "权限", "high", "open", "陈静", "需要支付项目仓库的写权限。"),
    ("办公网 IP 冲突", "韩梅", "网络", "high", "open", "", "电脑提示 IP 地址冲突，无法上网。"),
    ("杀毒软件过期提醒", "曹阳", "软件", "low", "resolved", "陈静", "杀毒软件每天弹窗提示授权过期。"),
    ("门禁卡失效", "许诺", "权限", "normal", "closed", "李楠", "门禁卡刷不开四楼的门。"),
    ("笔记本电池鼓包", "邓超", "硬件", "urgent", "open", "", "笔记本电池明显鼓起，底壳变形。"),
    ("办公软件激活失败", "彭丽", "软件", "normal", "in_progress", "陈静", "重装系统后办公软件无法激活。"),
    ("域账号被锁定", "蒋文", "账号", "high", "open", "李娜", "输错几次密码后域账号被锁定。"),
    ("申请外网白名单", "谢宇", "网络", "normal", "open", "", "需要访问供应商的接口地址。"),
    ("鼠标没有反应", "董洁", "硬件", "low", "resolved", "张伟", "无线鼠标换了电池也没有反应。"),
    ("考勤系统数据不同步", "人事部", "软件", "high", "in_progress", "李楠", "门禁打卡记录没有同步到考勤系统。"),
    ("申请共享盘财务目录权限", "吴倩", "权限", "normal", "open", "", "需要访问共享盘的财务目录。"),
    ("视频会议卡顿", "周涛", "网络", "normal", "resolved", "刘洋", "视频会议画面经常卡住。"),
    ("新员工开通邮箱", "人事部", "账号", "normal", "open", "", "市场部新员工钱多多下周一入职。"),
    ("扫描仪驱动安装", "冯雪", "硬件", "low", "in_progress", "张薇", "新扫描仪在电脑上识别不到。"),
    ("报销系统上传附件失败", "林静", "软件", "normal", "open", "陈静", "上传发票图片时一直转圈。"),
    ("机房空调告警", "运维组", "硬件", "urgent", "in_progress", "张伟", "二号机房空调温度告警。"),
    ("申请堡垒机账号", "何俊", "权限", "high", "resolved", "李娜", "需要通过堡垒机登录生产服务器。"),
    ("会议室预订系统登录不了", "宋佳", "账号", "low", "open", "", "预订系统提示账号不存在。"),
    ("无线网络信号弱", "罗敏", "网络", "low", "open", "刘洋", "靠窗工位的无线信号只有一格。"),
    ("财务软件升级", "财务部", "软件", "normal", "closed", "陈静", "财务软件需要升级到新版本。"),
]

# 工单序号（从 1 开始）、作者、内容、是否内部备注
COMMENTS = [
    (2, "张伟", "已经换过一根 HDMI 线，还是没有信号。", 0),
    (4, "刘洋", "已收集日志，怀疑是家用路由器的问题。", 1),
    (4, "郑凯", "换了网络也一样会断。", 0),
    (14, "李娜", "数据库连接数打满，正在排查。", 1),
    (15, "李楠", "已指导重新配置账户，问题解决。", 0),
    (26, "李楠", "同步任务在凌晨失败过一次。", 1),
    (32, "张伟", "已联系厂商维修，预计今天下午到。", 0),
]

# 类型、申请人、部门、金额、天数、事由、状态、审批意见
APPROVALS = [
    ("leave", "孙悦", "市场部", 0, 2, "家中有事", "pending", ""),
    ("expense", "郑凯", "销售部", 860, 0, "客户拜访交通费", "pending", ""),
    ("purchase", "张伟", "IT 部", 4200, 0, "采购备用显示器两台", "pending", ""),
    ("expense", "林静", "财务部", 320, 0, "部门团建餐费", "pending", ""),
    ("leave", "黄磊", "设计部", 0, 5, "年假", "pending", ""),
    ("expense", "高翔", "销售部", 2380, 0, "出差住宿费", "pending", ""),
    ("purchase", "行政部", "行政部", 1500, 0, "采购办公用品", "pending", ""),
    ("leave", "陈晨", "设计部", 0, 1, "看病", "pending", ""),
    ("expense", "周涛", "市场部", 150, 0, "打车费", "pending", ""),
    ("purchase", "刘洋", "IT 部", 12800, 0, "采购交换机", "pending", ""),
    ("expense", "唐亮", "研发部", 560, 0, "技术书籍", "approved", "同意"),
    ("leave", "罗敏", "行政部", 0, 3, "婚假", "approved", "祝新婚快乐"),
    ("expense", "杨帆", "研发部", 4100, 0, "参加技术大会", "rejected", "超出部门预算"),
    ("purchase", "陈静", "IT 部", 980, 0, "采购软件授权", "approved", "同意"),
]


# 近 7 天每天各分类新建的工单数，只画在 Canvas 统计图上
STATS = {
    "2026-05-06": (3, 2, 4, 1, 2),
    "2026-05-07": (2, 5, 3, 2, 1),
    "2026-05-08": (4, 7, 2, 3, 2),
    "2026-05-09": (1, 1, 2, 0, 1),
    "2026-05-10": (0, 1, 1, 1, 0),
    "2026-05-11": (5, 3, 4, 2, 3),
    "2026-05-12": (3, 2, 1, 2, 1),
}

# 标题、正文、状态
KB = [
    ("VPN 连接指南", "先确认客户端版本不低于 5.2，再用域账号登录；仍连不上请提交网络类工单。", "published"),
    ("打印机卡纸处理", "先打开后盖检查定影单元有没有残纸，再清理进纸辊。", "draft"),
    ("新员工账号开通流程", "人事部提交工单后，IT 在一个工作日内开通邮箱和域账号。", "published"),
    ("密码重置说明", "域账号密码可在自助平台重置，邮箱密码同步更新。", "published"),
    ("共享盘权限申请", "在工单里写明目录路径和需要的权限，由部门负责人审批。", "draft"),
]

# 周一到周日的值班人
DUTY = ["李娜", "李楠", "陈静", "刘洋", "张薇", "张伟", "王磊"]
PREFS = {"auto_assign": "on", "sms_remind": "off"}


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    n = len(TICKETS)
    ticket_rows = []
    for i, (title, requester, category, priority, status, assignee, desc) in enumerate(TICKETS, start=1):
        created = BASE_TIME - timedelta(hours=(n - i) * 5, minutes=rng.randint(0, 50))
        resolution = "已处理完毕。" if status in ("resolved", "closed") else ""
        ticket_rows.append(
            {
                "id": i,
                "title": title,
                "requester": requester,
                "category": category,
                "priority": priority,
                "status": status,
                "assignee": assignee,
                "description": desc,
                "resolution": resolution,
                "created_at": created,
                "updated_at": created + timedelta(minutes=rng.randint(10, 200)),
            }
        )
    comment_rows = [
        {
            "id": i,
            "ticket_id": t,
            "author": author,
            "body": body,
            "internal": internal,
            "created_at": ticket_rows[t - 1]["created_at"] + timedelta(minutes=30 + i),
        }
        for i, (t, author, body, internal) in enumerate(COMMENTS, start=1)
    ]
    approval_rows = []
    for i, (kind, applicant, dept, amount, days, reason, status, comment) in enumerate(APPROVALS, start=1):
        submitted = BASE_TIME - timedelta(hours=(len(APPROVALS) - i) * 7, minutes=rng.randint(0, 50))
        approval_rows.append(
            {
                "id": i,
                "kind": kind,
                "applicant": applicant,
                "department": dept,
                "amount": amount,
                "days": days,
                "reason": reason,
                "status": status,
                "comment": comment,
                "submitted_at": submitted,
                "decided_at": submitted + timedelta(hours=2) if status != "pending" else None,
            }
        )
    stats_rows = [
        {"day": day, "category": c, "count": n}
        for day, counts in STATS.items()
        for c, n in zip(CATEGORIES, counts, strict=True)
    ]
    kb_rows = [
        {
            "id": i,
            "title": t,
            "body": b,
            "status": st,
            "updated_at": BASE_TIME - timedelta(days=10 - i, minutes=rng.randint(0, 50)),
        }
        for i, (t, b, st) in enumerate(KB, start=1)
    ]
    return {
        "tickets": ticket_rows,
        "comments": comment_rows,
        "approvals": approval_rows,
        "daily_stats": stats_rows,
        "kb_articles": kb_rows,
        "duty": [{"weekday": i, "agent": a} for i, a in enumerate(DUTY, start=1)],
        "prefs": [{"name": k, "value": v} for k, v in PREFS.items()],
    }


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    with engine.begin() as conn:
        conn.execute(insert(tickets), data["tickets"])
        conn.execute(insert(comments), data["comments"])
        conn.execute(insert(approvals), data["approvals"])
        for table in (daily_stats, kb_articles, duty, prefs):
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
