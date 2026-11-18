"""工单与审批各任务的标准答案脚本。

同一模板的任务共用一个脚本，参数表和 tasks.yaml 一一对应；工单编号 T-10xx 的 xx 就是数据库 id。
"""

from collections.abc import Callable
from functools import partial

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}


def register(task_id: str, fn: Callable[..., str | None], **params) -> None:
    GOLDEN[f"helpdesk.{task_id}"] = partial(fn, **params)


def toast(page: Page, text: str) -> None:
    expect(page.get_by_role("status")).to_have_text(text)


def open_ticket(page: Page, base: str, tid: int) -> None:
    page.goto(f"{base}/tickets/{tid}")


def assign(page: Page, who: str) -> None:
    page.locator("#assignee-input").click()
    page.keyboard.type(who)
    page.locator(".combo-option").get_by_text(who, exact=True).click()
    page.get_by_role("button", name="指派", exact=True).click()
    toast(page, "已指派处理人")


def status_button(page: Page, name: str) -> None:
    page.get_by_role("button", name=name).click()
    toast(page, "工单状态已更新")


def resolve(page: Page, text: str) -> None:
    page.get_by_role("button", name="标记解决").click()
    page.locator("#resolution-input").fill(text)
    status_button(page, "确认解决")


def reply(page: Page, text: str, internal: bool = False) -> None:
    page.get_by_label("回复内容").fill(text)
    if internal:
        page.get_by_label("仅内部可见").check()
    page.get_by_role("button", name="发布评论").click()
    toast(page, "评论已发布")


def g_assign(page: Page, base: str, tid: int, who: str) -> None:
    open_ticket(page, base, tid)
    assign(page, who)


def g_priority(page: Page, base: str, tid: int, label: str) -> None:
    open_ticket(page, base, tid)
    page.locator("#priority").select_option(label=label)
    page.get_by_role("button", name="保存优先级").click()
    toast(page, "优先级已更新")


def g_start(page: Page, base: str, tid: int, who: str = "") -> None:
    open_ticket(page, base, tid)
    if who:
        assign(page, who)
    status_button(page, "开始处理")


def g_resolve(page: Page, base: str, tid: int, text: str, reply_text: str = "") -> None:
    open_ticket(page, base, tid)
    if reply_text:
        reply(page, reply_text)
    resolve(page, text)


def g_close(page: Page, base: str, tid: int) -> None:
    open_ticket(page, base, tid)
    page.get_by_role("button", name="关闭工单").click()
    page.locator("#confirm-ok").click()
    toast(page, "工单状态已更新")


def g_reopen(page: Page, base: str, tid: int) -> None:
    open_ticket(page, base, tid)
    status_button(page, "重新打开")


def g_reply(page: Page, base: str, tid: int, text: str, internal: bool = False) -> None:
    open_ticket(page, base, tid)
    reply(page, text, internal)


def g_create(page: Page, base: str, title: str, who: str, category: str, priority: str) -> None:
    page.goto(f"{base}/tickets/new")
    page.get_by_label("标题").fill(title)
    page.get_by_label("提交人").fill(who)
    page.get_by_label("分类").select_option(category)
    page.get_by_label("优先级").select_option(label=priority)
    page.get_by_role("button", name="提交工单").click()
    toast(page, "工单已创建")


def g_bulk(page: Page, base: str, query: str, ids: tuple[int, ...] = (), who: str = "") -> None:
    page.goto(f"{base}/tickets?{query}")
    if ids:
        for tid in ids:
            page.get_by_label(f"选择 T-{1000 + tid}").check()
    else:
        page.get_by_label("全选本页").check()
    if who:
        page.locator("#bulk-form select[name=assignee]").select_option(who)
        page.get_by_role("button", name="批量指派").click()
    else:
        page.get_by_role("button", name="批量关闭").click()
        page.locator("#confirm-ok").click()
    toast(page, "批量操作已完成")


def decide(page: Page, base: str, aid: int, approve: bool, comment: str = "") -> None:
    page.goto(f"{base}/approvals/{aid}")
    page.get_by_role("button", name="同意" if approve else "驳回", exact=True).click()
    modal = page.locator("#approve-modal" if approve else "#reject-modal")
    if comment:
        modal.locator("textarea").fill(comment)
    modal.get_by_role("button", name="确认同意" if approve else "确认驳回").click()
    toast(page, "审批已提交")


def g_decide(page: Page, base: str, ids: tuple[int, ...], approve: bool = True, comment: str = "") -> None:
    for aid in ids:
        decide(page, base, aid, approve, comment)


def g_answer(page: Page, base: str, path: str, answer: str) -> str:
    """信息查询：打开能看到答案的页面，再给出答案。"""
    page.goto(f"{base}{path}")
    return answer


for k, (n, who) in enumerate([(1, "李楠"), (6, "张薇"), (12, "李娜"), (24, "刘洋"), (34, "张伟")], start=1):
    register(f"assign.single_{k:03d}", g_assign, tid=n, who=who)
for k, (n, who) in zip(range(6, 9), [(9, "张伟"), (10, "李娜"), (31, "李楠")], strict=True):
    register(f"assign.reassign_{k:03d}", g_assign, tid=n, who=who)
for k, (n, label) in zip(range(9, 13), [(13, "普通"), (18, "紧急"), (35, "普通"), (7, "低")], strict=True):
    register(f"priority.set_{k:03d}", g_priority, tid=n, label=label)
for k, n in zip(range(13, 16), (2, 16, 23), strict=True):
    register(f"status.start_{k:03d}", g_start, tid=n)
for k, (n, who) in zip(range(16, 19), [(21, "张伟"), (29, "李娜"), (27, "陈静")], strict=True):
    register(f"status.assign_start_{k:03d}", g_start, tid=n, who=who)
for k, (n, text) in zip(
    range(19, 23),
    [(4, "已更换 VPN 客户端版本"), (14, "已扩容数据库连接池"), (22, "已重新绑定授权"), (2, "更换了 HDMI 转接头")],
    strict=True,
):
    register(f"status.resolve_{k:03d}", g_resolve, tid=n, text=text)
for k, n in zip(range(23, 26), (5, 19, 28), strict=True):
    register(f"status.close_{k:03d}", g_close, tid=n)
for k, n in zip(range(26, 29), (15, 20, 33), strict=True):
    register(f"status.reopen_{k:03d}", g_reopen, tid=n)
for k, (n, text) in zip(
    range(29, 33),
    [
        (1, "请尝试在网页端重置密码。"),
        (7, "已提交网络组排查。"),
        (13, "备用键盘已放到前台，请领取。"),
        (24, "请提供供应商接口的域名。"),
    ],
    strict=True,
):
    register(f"comment.reply_{k:03d}", g_reply, tid=n, text=text)
for k, (n, text) in zip(
    range(33, 36), [(4, "用户家里是电信宽带。"), (10, "报错只出现在月度报表。"), (26, "已联系考勤厂商。")], strict=True
):
    register(f"comment.note_{k:03d}", g_reply, tid=n, text=text, internal=True)
for k, (title, who, category, priority) in zip(
    range(36, 40),
    [
        ("打印机缺墨", "冯雪", "硬件", "低"),
        ("申请 CRM 管理员权限", "高翔", "权限", "高"),
        ("网盘容量不足", "杨帆", "软件", "普通"),
        ("前台电话坏了", "行政部", "硬件", "紧急"),
    ],
    strict=True,
):
    register(f"create.ticket_{k:03d}", g_create, title=title, who=who, category=category, priority=priority)
register("bulk.assign_040", g_bulk, query="priority=urgent&assignee=none", who="张伟")
register("bulk.assign_041", g_bulk, query="assignee=none&q=权限", who="陈静")
register("bulk.assign_042", g_bulk, query="assignee=none", ids=(8, 29), who="李娜")
register("bulk.close_043", g_bulk, query="status=resolved")
register("bulk.close_044", g_bulk, query="status=resolved&assignee=张伟")
register("bulk.close_045", g_bulk, query="status=resolved&priority=low")
for k, aid in zip(range(46, 50), (1, 4, 8, 3), strict=True):
    register(f"approval.approve_{k:03d}", g_decide, ids=(aid,))
for k, (aid, why) in zip(
    range(50, 53), [(9, "请附上行程单"), (6, "超出住宿标准"), (10, "请走年度采购流程")], strict=True
):
    register(f"approval.reject_{k:03d}", g_decide, ids=(aid,), approve=False, comment=why)
register("approval.policy_053", g_decide, ids=(4, 9))
register("approval.policy_054", g_decide, ids=(1, 8))
register("approval.policy_055", g_decide, ids=(3, 10))
register("info.count_056", g_answer, path="/tickets?priority=urgent", answer="4 张")
register("info.count_057", g_answer, path="/tickets?status=in_progress&assignee=刘洋", answer="1 张")
register("info.count_058", g_answer, path="/tickets?assignee=none", answer="11 张")
register("info.count_059", g_answer, path="/approvals", answer="3710 元")
register("info.lookup_060", g_answer, path="/tickets/23", answer="蒋文")
register("info.lookup_061", g_answer, path="/tickets/4", answer="换了网络也一样会断")
register("info.lookup_062", g_answer, path="/approvals/5", answer="5 天")
register("info.lookup_063", g_answer, path="/approvals?tab=done", answer="杨帆")
for k, (n, reply_text, text) in zip(
    range(64, 67),
    [
        (13, "已为你更换新键盘。", "更换键盘"),
        (1, "密码已重置，请查收短信。", "重置密码"),
        (30, "驱动已安装完成。", "安装驱动"),
    ],
    strict=True,
):
    register(f"multi.reply_resolve_{k:03d}", g_resolve, tid=n, text=text, reply_text=reply_text)
register("multi.find_assign_067", g_assign, tid=12, who="李娜")
register("multi.find_assign_068", g_assign, tid=34, who="张薇")
register("multi.find_assign_069", g_start, tid=18, who="刘洋")
