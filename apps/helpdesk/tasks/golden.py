"""Golden solution scripts for tickets and approvals tasks.

Tasks sharing a template reuse one handler; parameters match tasks.yaml 1:1.
Ticket ID T-10xx corresponds to database id xx.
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
    page.get_by_role("button", name="Assign", exact=True).click()
    toast(page, "Assignee updated")


def status_button(page: Page, name: str) -> None:
    page.get_by_role("button", name=name).click()
    toast(page, "Ticket status updated")


def resolve(page: Page, text: str) -> None:
    page.get_by_role("button", name="Mark Resolved").click()
    page.locator("#resolution-input").fill(text)
    status_button(page, "Confirm Resolution")


def reply(page: Page, text: str, internal: bool = False) -> None:
    page.get_by_label("Reply").fill(text)
    if internal:
        page.get_by_label("Internal only").check()
    page.get_by_role("button", name="Post Comment").click()
    toast(page, "Comment posted")


def g_assign(page: Page, base: str, tid: int, who: str) -> None:
    open_ticket(page, base, tid)
    assign(page, who)


def g_priority(page: Page, base: str, tid: int, label: str) -> None:
    open_ticket(page, base, tid)
    page.locator("#priority").select_option(label=label)
    page.get_by_role("button", name="Save Priority").click()
    toast(page, "Priority updated")


def g_start(page: Page, base: str, tid: int, who: str = "") -> None:
    open_ticket(page, base, tid)
    if who:
        assign(page, who)
    status_button(page, "Start Work")


def g_resolve(page: Page, base: str, tid: int, text: str, reply_text: str = "") -> None:
    open_ticket(page, base, tid)
    if reply_text:
        reply(page, reply_text)
    resolve(page, text)


def g_close(page: Page, base: str, tid: int) -> None:
    open_ticket(page, base, tid)
    page.get_by_role("button", name="Close Ticket").click()
    page.locator("#confirm-ok").click()
    toast(page, "Ticket status updated")


def g_reopen(page: Page, base: str, tid: int) -> None:
    open_ticket(page, base, tid)
    status_button(page, "Reopen")


def g_reply(page: Page, base: str, tid: int, text: str, internal: bool = False) -> None:
    open_ticket(page, base, tid)
    reply(page, text, internal)


def g_create(page: Page, base: str, title: str, who: str, category: str, priority: str) -> None:
    page.goto(f"{base}/tickets/new")
    page.get_by_label("Title").fill(title)
    page.get_by_label("Requester").fill(who)
    page.get_by_label("Category").select_option(category)
    page.get_by_label("Priority").select_option(label=priority)
    page.get_by_role("button", name="Submit Ticket").click()
    toast(page, "Ticket created")


def g_bulk(page: Page, base: str, query: str, ids: tuple[int, ...] = (), who: str = "") -> None:
    page.goto(f"{base}/tickets?{query}")
    if ids:
        for tid in ids:
            page.get_by_label(f"Select T-{1000 + tid}").check()
    else:
        page.get_by_label("Select all on page").check()
    if who:
        page.locator("#bulk-form select[name=assignee]").select_option(who)
        page.get_by_role("button", name="Bulk Assign").click()
    else:
        page.get_by_role("button", name="Bulk Close").click()
        page.locator("#confirm-ok").click()
    toast(page, "Bulk action completed")


def decide(page: Page, base: str, aid: int, approve: bool, comment: str = "") -> None:
    page.goto(f"{base}/approvals/{aid}")
    page.get_by_role("button", name="Approve" if approve else "Reject", exact=True).click()
    modal = page.locator("#approve-modal" if approve else "#reject-modal")
    if comment:
        modal.locator("textarea").fill(comment)
    modal.get_by_role("button", name="Confirm Approve" if approve else "Confirm Reject").click()
    toast(page, "Decision submitted")


def g_decide(page: Page, base: str, ids: tuple[int, ...], approve: bool = True, comment: str = "") -> None:
    for aid in ids:
        decide(page, base, aid, approve, comment)


def g_answer(page: Page, base: str, path: str, answer: str) -> str:
    """Information lookup: open the page containing the answer and return it."""
    page.goto(f"{base}{path}")
    return answer


for k, (n, who) in enumerate(
    [(1, "Ellen Park"), (6, "Danielle Reed"), (12, "Elena Park"), (24, "Owen Brooks"), (34, "Daniel Reed")],
    start=1,
):
    register(f"assign.single_{k:03d}", g_assign, tid=n, who=who)
for k, (n, who) in zip(range(6, 9), [(9, "Daniel Reed"), (10, "Elena Park"), (31, "Ellen Park")], strict=True):
    register(f"assign.reassign_{k:03d}", g_assign, tid=n, who=who)
for k, (n, label) in zip(range(9, 13), [(13, "Normal"), (18, "Urgent"), (35, "Normal"), (7, "Low")], strict=True):
    register(f"priority.set_{k:03d}", g_priority, tid=n, label=label)
for k, n in zip(range(13, 16), (2, 16, 23), strict=True):
    register(f"status.start_{k:03d}", g_start, tid=n)
for k, (n, who) in zip(range(16, 19), [(21, "Daniel Reed"), (29, "Elena Park"), (27, "Claire Lin")], strict=True):
    register(f"status.assign_start_{k:03d}", g_start, tid=n, who=who)
for k, (n, text) in zip(
    range(19, 23),
    [
        (4, "Switched VPN client version"),
        (14, "Expanded database connection pool"),
        (22, "Rebound software license"),
        (2, "Replaced HDMI adapter"),
    ],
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
        (1, "Please try resetting your password on the web portal."),
        (7, "Escalated to the network team for investigation."),
        (13, "A spare keyboard is at the front desk for pickup."),
        (24, "Please provide the vendor API domain name."),
    ],
    strict=True,
):
    register(f"comment.reply_{k:03d}", g_reply, tid=n, text=text)
for k, (n, text) in zip(
    range(33, 36),
    [
        (4, "User is on home fiber broadband."),
        (10, "Error only occurs on monthly reports."),
        (26, "Contacted the attendance system vendor."),
    ],
    strict=True,
):
    register(f"comment.note_{k:03d}", g_reply, tid=n, text=text, internal=True)
for k, (title, who, category, priority) in zip(
    range(36, 40),
    [
        ("Printer out of toner", "Sophie Feng", "Hardware", "Low"),
        ("Request CRM admin access", "Sean Gao", "Access", "High"),
        ("Cloud drive storage full", "Evan Yang", "Software", "Normal"),
        ("Front desk phone broken", "Admin", "Hardware", "Urgent"),
    ],
    strict=True,
):
    register(f"create.ticket_{k:03d}", g_create, title=title, who=who, category=category, priority=priority)
register("bulk.assign_040", g_bulk, query="priority=urgent&assignee=none", who="Daniel Reed")
register("bulk.assign_041", g_bulk, query="assignee=none&q=access", who="Claire Lin")
register("bulk.assign_042", g_bulk, query="assignee=none", ids=(8, 29), who="Elena Park")
register("bulk.close_043", g_bulk, query="status=resolved")
register("bulk.close_044", g_bulk, query="status=resolved&assignee=Daniel+Reed")
register("bulk.close_045", g_bulk, query="status=resolved&priority=low")
for k, aid in zip(range(46, 50), (1, 4, 8, 3), strict=True):
    register(f"approval.approve_{k:03d}", g_decide, ids=(aid,))
for k, (aid, why) in zip(
    range(50, 53),
    [
        (9, "Please attach the trip receipt"),
        (6, "Exceeds hotel allowance"),
        (10, "Use the annual procurement process"),
    ],
    strict=True,
):
    register(f"approval.reject_{k:03d}", g_decide, ids=(aid,), approve=False, comment=why)
register("approval.policy_053", g_decide, ids=(4, 9))
register("approval.policy_054", g_decide, ids=(1, 8))
register("approval.policy_055", g_decide, ids=(3, 10))
register("info.count_056", g_answer, path="/tickets?priority=urgent", answer="4 tickets")
register("info.count_057", g_answer, path="/tickets?status=in_progress&assignee=Owen+Brooks", answer="1 ticket")
register("info.count_058", g_answer, path="/tickets?assignee=none", answer="11 tickets")
register("info.count_059", g_answer, path="/approvals", answer="3710 CNY")
register("info.lookup_060", g_answer, path="/tickets/23", answer="Victor Jiang")
register("info.lookup_061", g_answer, path="/tickets/4", answer="It still disconnects even after switching networks.")
register("info.lookup_062", g_answer, path="/approvals/5", answer="5 days")
register("info.lookup_063", g_answer, path="/approvals?tab=done", answer="Evan Yang")
for k, (n, reply_text, text) in zip(
    range(64, 67),
    [
        (13, "Replaced with a new keyboard for you.", "Replaced keyboard"),
        (1, "Password has been reset. Please check your SMS.", "Reset password"),
        (30, "Driver installation is complete.", "Installed driver"),
    ],
    strict=True,
):
    register(f"multi.reply_resolve_{k:03d}", g_resolve, tid=n, text=text, reply_text=reply_text)
register("multi.find_assign_067", g_assign, tid=12, who="Elena Park")
register("multi.find_assign_068", g_assign, tid=34, who="Danielle Reed")
register("multi.find_assign_069", g_start, tid=18, who="Owen Brooks")
