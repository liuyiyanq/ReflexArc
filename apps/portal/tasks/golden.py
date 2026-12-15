"""Golden reference scripts for Enterprise Portal tasks.

Tasks sharing a template reuse one handler, with parameters matching tasks.yaml 1-to-1.
Notice management lives inside an iframe (operated via frame_locator); the home page chart
is clicked using page coordinates from window.__hits; notification settings use closed Shadow DOM
and are clicked using coordinates from window.__hitPoint.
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
    page.get_by_label(f"Book Room {room} {hour}:00").click()
    page.locator("#book-title").fill(title)
    page.locator("#book-hours").select_option(str(hours))
    page.get_by_role("button", name="Confirm Booking").click()
    toast(page, "Booking confirmed")


def cancel(page: Page, base: str, day: str, booking_id: int) -> None:
    page.goto(f"{base}/rooms?day={day}")
    page.locator(f".slot-busy[data-id='{booking_id}']").click()
    page.get_by_role("button", name="Cancel Booking").click()
    page.locator("#confirm-ok").click()
    toast(page, "Booking cancelled")


def g_reschedule(page: Page, base: str, old_day: str, booking_id: int, room: str, day: str, hour: int, title: str):
    cancel(page, base, old_day, booking_id)
    book(page, base, room, day, hour, title)


def g_answer(page: Page, base: str, path: str, answer: str) -> str:
    """Information lookup: open the page containing the answer and return it."""
    page.goto(f"{base}{path}")
    return answer


def notice_frame(page: Page, base: str):
    page.goto(f"{base}/notices")
    return page.frame_locator("#notice-frame")


def g_notice_op(page: Page, base: str, title: str, button: str) -> None:
    frame = notice_frame(page, base)
    frame.get_by_role("row", name=title).get_by_role("button", name=button, exact=True).click()
    expect(frame.get_by_role("status")).to_have_text("Notice updated")


def g_notice_create(page: Page, base: str, title: str, body: str, publish: bool = True) -> None:
    frame = notice_frame(page, base)
    frame.get_by_role("link", name="New Notice").click()
    frame.get_by_label("Title").fill(title)
    frame.get_by_label("Body").fill(body)
    if publish:
        frame.get_by_label("Publish immediately").check()
    frame.get_by_role("button", name="Save Notice").click()
    expect(frame.get_by_role("status")).to_have_text("Notice created")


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
    expect(page.locator("h1")).to_contain_text("Visits")
    return answer


def tap(page: Page, hit_id: str) -> None:
    """Click a control inside a closed Shadow DOM component."""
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
    page.get_by_role("button", name="Save Settings").click()
    toast(page, "Settings saved")


def g_profile(page: Page, base: str, label: str, value: str) -> None:
    page.goto(f"{base}/profile")
    page.get_by_label(label).fill(value)
    page.get_by_role("button", name="Save Profile").click()
    toast(page, "Profile saved")


for k, (room, day, hour, title) in enumerate(
    [
        ("B", "2026-06-09", 11, "Project Sync"),
        ("A", "2026-06-10", 15, "Budget Review"),
        ("C", "2026-06-11", 13, "Candidate Interview"),
        ("D", "2026-06-08", 11, "Weekly Plan"),
        ("A", "2026-06-12", 16, "Friday Retro"),
    ],
    start=1,
):
    register(f"room.book_{k:03d}", book, room=room, day=day, hour=hour, title=title)
for k, (room, day, hour, title) in zip(
    range(6, 9),
    [
        ("D", "2026-06-09", 16, "Training Prep"),
        ("A", "2026-06-11", 14, "Quarterly Planning"),
        ("C", "2026-06-10", 9, "Dept Weekly"),
    ],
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
    register(f"room.find_free_{k:03d}", g_answer, path=f"/rooms?day={day}", answer=f"Room {room}")
register(
    "room.reschedule_017",
    g_reschedule,
    old_day="2026-06-11",
    booking_id=17,
    room="A",
    day="2026-06-11",
    hour=16,
    title="Spec Review",
)
register(
    "room.reschedule_018",
    g_reschedule,
    old_day="2026-06-09",
    booking_id=8,
    room="B",
    day="2026-06-09",
    hour=11,
    title="Dept Sync",
)
register(
    "room.reschedule_019",
    g_reschedule,
    old_day="2026-06-10",
    booking_id=16,
    room="D",
    day="2026-06-11",
    hour=16,
    title="Weekly Report",
)
for k, (path, answer) in zip(
    range(20, 30),
    [
        ("/people/8", "8202"),
        ("/people/3", "8103"),
        ("/people?page=3", "Owen Clark"),
        ("/people/12", "8303"),
        ("/people?dept=Engineering", "7 people"),
        ("/people?dept=Sales", "3 sales reps"),
        ("/people?dept=Marketing", "4 people"),
        ("/people?dept=Finance", "Mark Turner"),
        ("/people?dept=HR", "Rachel Adams"),
        ("/people/17", "8601"),
    ],
    strict=True,
):
    tpl = "people.phone" if k < 24 else "people.count" if k < 27 else "people.manager"
    register(f"{tpl}_{k:03d}", g_answer, path=path, answer=answer)
register("notice.pin_030", g_notice_op, title="Dragon Boat Holiday Schedule", button="Pin")
register("notice.pin_031", g_notice_op, title="Mid-Year Team Building Signup", button="Pin")
register("notice.pin_032", g_notice_op, title="Office Fire Drill Notice", button="Unpin")
register("notice.publish_033", g_notice_op, title="Cafeteria Menu Update", button="Publish")
register("notice.publish_034", g_notice_op, title="Parking Garage Work Notice", button="Publish")
register("notice.publish_035", g_notice_op, title="New Expense Process Launch", button="Unpublish")
register(
    "notice.create_036",
    g_notice_create,
    title="AC Cleaning Notice",
    body="All floors will have their AC units cleaned on June 14.",
)
register(
    "notice.create_037",
    g_notice_create,
    title="Weekend Overtime Registration",
    body="Please register with Administration one day in advance for weekend overtime.",
)
register(
    "notice.create_038",
    g_notice_create,
    title="July Team Building Preview",
    body="The location for the July team building event is TBD.",
    publish=False,
)
register("notice.read_039", g_notice_read, title="Dragon Boat Holiday Schedule", answer="3 days")
register("notice.read_040", g_notice_read, title="Office Fire Drill Notice", answer="June 10")
register("notice.read_041", g_notice_read, title="Parking Garage Work Notice", answer="Level B2")
for k, answer in zip(range(42, 49), ["2710", "2400", "1800", "2870", "June 5", "June 7", "1360"], strict=True):
    register(f"{'chart.day' if k < 46 else 'chart.extreme'}_{k:03d}", g_chart, answer=answer)
register("chart.channel_049", g_channel, day="2026-06-05", answer="1130")
register("chart.channel_050", g_channel, day="2026-06-03", answer="420")
register("chart.channel_051", g_channel, day="2026-06-02", answer="1350")
for k, name in zip(range(52, 56), ["email_notify", "sms_notify", "weekly_digest", "app_notify"], strict=True):
    register(f"settings.toggle_{k:03d}", g_settings, switches=(name,))
register("settings.language_056", g_settings, language="English")
register("settings.language_057", g_settings, language="Traditional Chinese")
register("profile.edit_058", g_profile, label="Desk", value="3F-021")
register("profile.edit_059", g_profile, label="Signature", value="Contact Administration for assistance")
register("profile.edit_060", g_profile, label="Mobile", value="13800001234")
register("mixed.book_for_061", book, room="A", day="2026-06-10", hour=15, title="Reconcile with Mark Turner")
register("mixed.who_booked_062", g_answer, path="/rooms?day=2026-06-09", answer="Room B")
register("mixed.notice_from_chart_063", g_notice_create, title="Last Week Visits", body="3000")
