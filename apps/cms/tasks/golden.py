"""Golden solution scripts for content management tasks.

The body editor lives inside an iframe and is driven via frame_locator; closed Shadow DOM
components are clicked using coordinates exposed by window.__hitPoint.
"""

from collections.abc import Callable

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}
TITLES = {
    1: "Spring New Arrivals Announcement",
    2: "May Day Sale Preview",
    3: "How to Choose a Good Pan",
    5: "Loyalty Points Policy Update",
    6: "Summer Cooling Sale",
    7: "Ten Storage Tips",
    8: "Store Renovation Closure Notice",
    9: "Beginner Tea Brewing Guide",
    10: "618 Sale Merchant Recruitment Guide",
    11: "Supply Chain Weekly Issue 15",
    12: "Legacy App End-of-Support Notice",
}


def golden(task_id: str) -> Callable[[Golden], Golden]:
    def register(fn: Golden) -> Golden:
        GOLDEN[task_id] = fn
        return fn

    return register


def open_edit(page: Page, base: str, article_id: int) -> None:
    page.goto(f"{base}/")
    page.get_by_role("row", name=TITLES[article_id]).get_by_role("link", name="Edit").click()
    page.wait_for_url(f"**/articles/{article_id}/edit")


def tap(page: Page, hit_id: str) -> None:
    """Click a control inside a closed Shadow DOM component."""
    page.wait_for_function("(id) => window.__hitPoint && window.__hitPoint(id)", arg=hit_id)
    p = page.evaluate("(id) => window.__hitPoint(id)", hit_id)
    page.mouse.click(p["x"], p["y"])


def add_tag(page: Page, tag: str) -> None:
    tap(page, "tags:input")
    page.keyboard.type(tag)
    tap(page, "tags:add")


def pick_category(page: Page, category: str) -> None:
    tap(page, "category:open")
    tap(page, f"category:option:{category}")


def editor(page: Page):
    return page.frame_locator("#body-frame").locator("#editor")


def append_body(page: Page, text: str) -> None:
    ed = editor(page)
    ed.click()
    ed.press("Control+End")
    ed.press("End")
    page.keyboard.type(text)


def save(page: Page, msg: str = "Article saved") -> None:
    page.get_by_role("button", name="Save Article").click()
    expect(page.get_by_role("status")).to_have_text(msg)


@golden("cms.body.append_001")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 7)
    append_body(page, "Feel free to share your storage tips in the comments.")
    save(page)


@golden("cms.body.replace_002")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 12)
    page.frame_locator("#body-frame").get_by_role("button", name="Clear Body").click()
    page.keyboard.type("Support for the legacy app ended on July 1.")
    save(page)


@golden("cms.body.hr_003")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 3)
    page.frame_locator("#body-frame").get_by_role("button", name="Insert Divider").click()
    save(page)


@golden("cms.tags.add_004")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 9)
    add_tag(page, "beginner")
    save(page)


@golden("cms.tags.remove_005")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 2)
    tap(page, "tags:remove:holiday")
    save(page)


@golden("cms.tags.only_006")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 3)
    tap(page, "tags:remove:cookware")
    tap(page, "tags:remove:buying")
    save(page)


@golden("cms.status.publish_007")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 5)
    tap(page, "status:switch")
    save(page)


@golden("cms.status.unpublish_008")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 11)
    tap(page, "status:switch")
    save(page)


@golden("cms.category.change_009")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 8)
    pick_category(page, "Industry News")
    save(page)


@golden("cms.featured.on_010")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 3)
    tap(page, "featured:switch")
    save(page)


@golden("cms.featured.off_011")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 8)
    tap(page, "featured:switch")
    tap(page, "tags:remove:pinned")
    save(page)


@golden("cms.title.rename_012")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 9)
    page.get_by_label("Title").fill("Introductory Tea Brewing Guide")
    save(page)


@golden("cms.multi.publish_events_013")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/?status=draft")
    ids = [i for i, t in TITLES.items() if page.get_by_role("row", name=t).filter(has_text="Events").count()]
    for i in ids:
        open_edit(page, base, i)
        tap(page, "status:switch")
        save(page)


@golden("cms.multi.category_publish_014")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 10)
    pick_category(page, "Industry News")
    tap(page, "status:switch")
    save(page)


@golden("cms.multi.tag_body_015")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 6)
    add_tag(page, "cooling")
    append_body(page, "Final interpretation of this event belongs to our store.")
    save(page)


@golden("cms.create.draft_016")
def _(page: Page, base: str) -> None:
    page.get_by_role("link", name="New Article").first.click()
    page.get_by_label("Title").fill("Dragon Boat Festival Holiday Schedule")
    pick_category(page, "Events")
    editor(page).click()
    page.keyboard.type("Orders will ship as usual during the Dragon Boat Festival.")
    save(page, "Article created")


@golden("cms.create.publish_017")
def _(page: Page, base: str) -> None:
    page.get_by_role("link", name="New Article").first.click()
    page.get_by_label("Title").fill("July New Arrivals Preview")
    add_tag(page, "new")
    tap(page, "status:switch")
    save(page, "Article created")


@golden("cms.delete.article_018")
def _(page: Page, base: str) -> None:
    page.get_by_role("row", name=TITLES[12]).get_by_role("button", name="Delete").click()
    page.locator("#confirm-modal").get_by_role("button", name="Confirm").click()
    expect(page.get_by_role("status")).to_have_text("Article deleted")


@golden("cms.info.event_date_019")
def _(page: Page, base: str) -> str:
    open_edit(page, base, 6)
    text = editor(page).inner_text()
    return text[text.index("starts on ") + len("starts on ") : text.index(",")].strip()


@golden("cms.info.tag_count_020")
def _(page: Page, base: str) -> str:
    open_edit(page, base, 7)
    n = page.evaluate("() => document.querySelector('cms-tags input[type=hidden]').value.split(',').length")
    return f"{n} tags"
