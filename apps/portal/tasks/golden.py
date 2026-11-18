"""企业门户各任务的标准答案脚本。

同一模板的任务共用一个脚本，参数表和 tasks.yaml 一一对应。公告管理在 iframe 里，用 frame_locator 操作；
首页图表按 window.__hits 的页面坐标点击；通知设置是封闭 Shadow DOM，按 window.__hitPoint 给出的坐标点击。
"""

from collections.abc import Callable
from functools import partial

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}


def register(task_id: str, fn: Callable[..., str | None], **params) -> None:
    GOLDEN[f"portal.{task_id}"] = partial(fn, **params)


def toast(page: Page, text: str) -> None:
    expect(page.get_by_role("status")).to_have_text(text)


def book(page: Page, base: str, room: str, day: str, hour: int, title: str, hours: int = 1) -> None:
    page.goto(f"{base}/rooms?day={day}")
    page.get_by_label(f"预订 {room} 会议室 {hour}:00").click()
    page.locator("#book-title").fill(title)
    page.locator("#book-hours").select_option(str(hours))
    page.get_by_role("button", name="确认预订").click()
    toast(page, "预订成功")


def cancel(page: Page, base: str, day: str, booking_id: int) -> None:
    page.goto(f"{base}/rooms?day={day}")
    page.locator(f".slot-busy[data-id='{booking_id}']").click()
    page.get_by_role("button", name="取消预订").click()
    page.locator("#confirm-ok").click()
    toast(page, "已取消预订")


def g_reschedule(page: Page, base: str, old_day: str, booking_id: int, room: str, day: str, hour: int, title: str):
    cancel(page, base, old_day, booking_id)
    book(page, base, room, day, hour, title)


def g_answer(page: Page, base: str, path: str, answer: str) -> str:
    """信息查询：打开能看到答案的页面，再给出答案。"""
    page.goto(f"{base}{path}")
    return answer


def notice_frame(page: Page, base: str):
    page.goto(f"{base}/notices")
    return page.frame_locator("#notice-frame")


def g_notice_op(page: Page, base: str, title: str, button: str) -> None:
    frame = notice_frame(page, base)
    frame.get_by_role("row", name=title).get_by_role("button", name=button).click()
    expect(frame.get_by_role("status")).to_have_text("公告已更新")


def g_notice_create(page: Page, base: str, title: str, body: str, publish: bool = True) -> None:
    frame = notice_frame(page, base)
    frame.get_by_role("link", name="新建公告").click()
    frame.get_by_label("标题").fill(title)
    frame.get_by_label("正文").fill(body)
    if publish:
        frame.get_by_label("立即发布").check()
    frame.get_by_role("button", name="保存公告").click()
    expect(frame.get_by_role("status")).to_have_text("公告已创建")


def g_notice_read(page: Page, base: str, title: str, answer: str) -> str:
    frame = notice_frame(page, base)
    frame.get_by_role("link", name=title).click()
    expect(frame.get_by_role("heading", name=title)).to_be_visible()
    return answer


def g_chart(page: Page, base: str, answer: str) -> str:
    page.goto(f"{base}/")
    page.wait_for_function("window.__hits && window.__hits.length === 7")
    return answer


def g_channel(page: Page, base: str, day: str, answer: str) -> str:
    page.goto(f"{base}/")
    page.wait_for_function("window.__hits && window.__hits.length === 7")
    h = page.evaluate("(id) => window.__hits.find(h => h.id === id)", day)
    with page.expect_navigation():
        page.mouse.click(h["x"], h["y"])
    expect(page.locator("h1")).to_contain_text("访问量")
    return answer


def tap(page: Page, hit_id: str) -> None:
    """点击封闭 Shadow DOM 组件里的控件。"""
    page.wait_for_function("(id) => window.__hitPoint && window.__hitPoint(id)", arg=hit_id)
    p = page.evaluate("(id) => window.__hitPoint(id)", hit_id)
    page.mouse.click(p["x"], p["y"])


def g_settings(page: Page, base: str, switches: tuple[str, ...] = (), language: str = "") -> None:
    page.goto(f"{base}/settings")
    for name in switches:
        tap(page, f"{name}:switch")
    if language:
        tap(page, "language:open")
        tap(page, f"language:option:{language}")
    page.get_by_role("button", name="保存设置").click()
    toast(page, "设置已保存")


def g_profile(page: Page, base: str, label: str, value: str) -> None:
    page.goto(f"{base}/profile")
    page.get_by_label(label).fill(value)
    page.get_by_role("button", name="保存资料").click()
    toast(page, "个人资料已保存")


for k, (room, day, hour, title) in enumerate(
    [
        ("B", "2026-06-09", 11, "项目同步"),
        ("A", "2026-06-10", 15, "预算评审"),
        ("C", "2026-06-11", 13, "候选人面试"),
        ("D", "2026-06-08", 11, "周计划"),
        ("A", "2026-06-12", 16, "周五复盘"),
    ],
    start=1,
):
    register(f"room.book_{k:03d}", book, room=room, day=day, hour=hour, title=title)
for k, (room, day, hour, title) in zip(
    range(6, 9),
    [("D", "2026-06-09", 16, "培训准备"), ("A", "2026-06-11", 14, "季度规划"), ("C", "2026-06-10", 9, "部门周会")],
    strict=True,
):
    register(f"room.book_long_{k:03d}", book, room=room, day=day, hour=hour, title=title, hours=2)
for k, (day, bid) in zip(
    range(9, 13), [("2026-06-10", 13), ("2026-06-10", 16), ("2026-06-08", 4), ("2026-06-12", 23)], strict=True
):
    register(f"room.cancel_{k:03d}", cancel, day=day, booking_id=bid)
for k, (day, room) in zip(
    range(13, 17), [("2026-06-09", "D"), ("2026-06-12", "C"), ("2026-06-08", "B"), ("2026-06-10", "C")], strict=True
):
    register(f"room.find_free_{k:03d}", g_answer, path=f"/rooms?day={day}", answer=f"{room} 会议室")
register(
    "room.reschedule_017",
    g_reschedule,
    old_day="2026-06-11",
    booking_id=17,
    room="A",
    day="2026-06-11",
    hour=16,
    title="需求评审",
)
register(
    "room.reschedule_018",
    g_reschedule,
    old_day="2026-06-09",
    booking_id=8,
    room="B",
    day="2026-06-09",
    hour=11,
    title="部门例会",
)
register(
    "room.reschedule_019",
    g_reschedule,
    old_day="2026-06-10",
    booking_id=16,
    room="D",
    day="2026-06-11",
    hour=16,
    title="周报整理",
)
for k, (path, answer) in zip(
    range(20, 30),
    [
        ("/people/8", "8202"),
        ("/people/3", "8103"),
        ("/people?page=3", "胡军"),
        ("/people/12", "8303"),
        ("/people?dept=研发部", "7 人"),
        ("/people?dept=销售部", "3 位"),
        ("/people?dept=市场部", "4 人"),
        ("/people?dept=财务部", "钱峰"),
        ("/people?dept=人事部", "刘婷"),
        ("/people/17", "8601"),
    ],
    strict=True,
):
    tpl = "people.phone" if k < 24 else "people.count" if k < 27 else "people.manager"
    register(f"{tpl}_{k:03d}", g_answer, path=path, answer=answer)
register("notice.pin_030", g_notice_op, title="端午节放假安排", button="置顶")
register("notice.pin_031", g_notice_op, title="年中团建报名", button="置顶")
register("notice.pin_032", g_notice_op, title="办公区消防演练通知", button="取消置顶")
register("notice.publish_033", g_notice_op, title="食堂菜单调整", button="发布")
register("notice.publish_034", g_notice_op, title="停车场施工通知", button="发布")
register("notice.publish_035", g_notice_op, title="新版报销流程上线", button="撤回")
register("notice.create_036", g_notice_create, title="空调清洗通知", body="6 月 14 日清洗各楼层空调。")
register("notice.create_037", g_notice_create, title="周末加班登记", body="周末加班请提前一天到行政部登记。")
register("notice.create_038", g_notice_create, title="七月团建预告", body="七月团建地点待定。", publish=False)
register("notice.read_039", g_notice_read, title="端午节放假安排", answer="3 天")
register("notice.read_040", g_notice_read, title="办公区消防演练通知", answer="6 月 10 日")
register("notice.read_041", g_notice_read, title="停车场施工通知", answer="B2 层")
for k, answer in zip(range(42, 49), ["2710", "2400", "1800", "2870", "6 月 5 日", "6 月 7 日", "1360"], strict=True):
    register(f"{'chart.day' if k < 46 else 'chart.extreme'}_{k:03d}", g_chart, answer=answer)
register("chart.channel_049", g_channel, day="2026-06-05", answer="1130")
register("chart.channel_050", g_channel, day="2026-06-03", answer="420")
register("chart.channel_051", g_channel, day="2026-06-02", answer="1350")
for k, name in zip(range(52, 56), ["email_notify", "sms_notify", "weekly_digest", "app_notify"], strict=True):
    register(f"settings.toggle_{k:03d}", g_settings, switches=(name,))
register("settings.language_056", g_settings, language="English")
register("settings.language_057", g_settings, language="繁體中文")
register("profile.edit_058", g_profile, label="工位", value="3F-021")
register("profile.edit_059", g_profile, label="个性签名", value="有事请找行政部")
register("profile.edit_060", g_profile, label="手机号", value="13800001234")
register("mixed.book_for_061", book, room="A", day="2026-06-10", hour=15, title="和钱峰对账")
register("mixed.who_booked_062", g_answer, path="/rooms?day=2026-06-09", answer="B 会议室")
register("mixed.notice_from_chart_063", g_notice_create, title="上周访问量", body="3000")
