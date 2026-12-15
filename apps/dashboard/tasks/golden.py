"""Golden scripts for dashboard tasks: chart elements are clicked via page coordinates
registered in window.__hits, proving tasks can be completed through the UI.

Information-reading tasks compute answers from the chart data embedded in the page,
whose values are also drawn on the Canvas.
"""

import json
import re
from collections.abc import Callable

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}


def golden(task_id: str) -> Callable[[Golden], Golden]:
    def register(fn: Golden) -> Golden:
        GOLDEN[task_id] = fn
        return fn

    return register


def chart(page: Page):
    m = re.search(r"Charts\.\w+\(document\.getElementById\('chart'\), (.*)\);</script>", page.content())
    return json.loads(m.group(1))


def click_hit(page: Page, hit_id: str) -> None:
    page.wait_for_function("window.__hits && window.__hits.length > 0")
    h = page.evaluate("(id) => window.__hits.find(h => h.id === id)", hit_id)
    assert h, f"No {hit_id} found on canvas"
    page.mouse.click(h["x"], h["y"])


def click_and_wait(page: Page, hit_id: str) -> None:
    """Click a canvas button that submits a form and wait for the page to reload."""
    with page.expect_navigation():
        click_hit(page, hit_id)


def toast(page: Page, text: str) -> None:
    expect(page.get_by_role("status")).to_have_text(text)


def open_month(page: Page, base: str, month: str) -> None:
    page.goto(f"{base}/")
    click_hit(page, month)
    page.wait_for_url(f"**/month/{month}")


def toggle_anomaly(page: Page, base: str, month: str, msg: str) -> None:
    open_month(page, base, month)
    click_and_wait(page, "anomaly")
    toast(page, msg)


def annotate(page: Page, base: str, day: str, content: str) -> None:
    open_month(page, base, day[:7])
    click_hit(page, day)
    page.get_by_label("Annotation").fill(content)
    page.get_by_role("button", name="Save Annotation").click()
    toast(page, "Annotation added")


def set_key(page: Page, base: str, region: str, msg: str) -> None:
    page.goto(f"{base}/regions")
    click_hit(page, region)
    click_and_wait(page, "key")
    toast(page, msg)


def peak_day(page: Page, base: str, month: str, highest: bool) -> str:
    open_month(page, base, month)
    days = chart(page)["days"]
    pick = max if highest else min
    return pick(days, key=lambda d: d["revenue"])["day"]


@golden("dash.info.top_month_001")
def _(page: Page, base: str) -> str:
    return max(chart(page), key=lambda d: d["revenue"])["month"]


@golden("dash.info.month_revenue_002")
def _(page: Page, base: str) -> str:
    v = next(d for d in chart(page) if d["month"] == "2026-02")["revenue"]
    return f"{v / 10000:.2f}"


@golden("dash.info.lowest_month_003")
def _(page: Page, base: str) -> str:
    return min(chart(page), key=lambda d: d["revenue"])["month"]


@golden("dash.info.top_region_share_004")
def _(page: Page, base: str) -> str:
    page.goto(f"{base}/regions")
    return f"{chart(page)[0]['share']}%"


@golden("dash.info.second_region_005")
def _(page: Page, base: str) -> str:
    page.goto(f"{base}/regions")
    return chart(page)[1]["name"]


@golden("dash.info.peak_day_006")
def _(page: Page, base: str) -> str:
    return f"Day {int(peak_day(page, base, '2026-02', True)[8:])}"


@golden("dash.info.anomaly_count_007")
def _(page: Page, base: str) -> str:
    return str(sum(d["anomaly"] for d in chart(page)))


@golden("dash.anomaly.mark_008")
def _(page: Page, base: str) -> None:
    toggle_anomaly(page, base, "2025-11", "Marked as anomaly month")


@golden("dash.anomaly.unmark_009")
def _(page: Page, base: str) -> None:
    toggle_anomaly(page, base, "2025-08", "Anomaly mark removed")


@golden("dash.anomaly.lowest_010")
def _(page: Page, base: str) -> None:
    lowest = min(chart(page), key=lambda d: d["revenue"])["month"]
    toggle_anomaly(page, base, lowest, "Marked as anomaly month")


@golden("dash.annotate.day_011")
def _(page: Page, base: str) -> None:
    annotate(page, base, "2026-01-15", "Spring Festival Sale")


@golden("dash.annotate.peak_012")
def _(page: Page, base: str) -> None:
    annotate(page, base, peak_day(page, base, "2026-02", True), "Peak")


@golden("dash.annotate.delete_013")
def _(page: Page, base: str) -> None:
    page.get_by_role("listitem").filter(has_text="New Year").get_by_role("button", name="Delete").click()
    toast(page, "Annotation deleted")


@golden("dash.multi.anomaly_note_014")
def _(page: Page, base: str) -> None:
    toggle_anomaly(page, base, "2026-03", "Marked as anomaly month")
    annotate(page, base, peak_day(page, base, "2026-03", False), "System Outage")


@golden("dash.region.key_015")
def _(page: Page, base: str) -> None:
    set_key(page, base, "South", "Set as key region")


@golden("dash.region.smallest_016")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/regions")
    set_key(page, base, chart(page)[-1]["name"], "Set as key region")


@golden("dash.region.switch_017")
def _(page: Page, base: str) -> None:
    set_key(page, base, "East", "Removed from key regions")
    set_key(page, base, "North", "Set as key region")


def alert_id(page: Page, name: str) -> int:
    return next(r["id"] for r in chart(page) if r["name"] == name)


@golden("dash.alert.disable_018")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/alerts")
    click_and_wait(page, f"switch:{alert_id(page, 'High Refund Rate')}")
    toast(page, "Alert rule updated")


@golden("dash.alert.enable_019")
def _(page: Page, base: str) -> None:
    click_and_wait(page, f"switch:{alert_id(page, 'Sudden Order Drop')}")
    toast(page, "Alert rule updated")


@golden("dash.alert.threshold_020")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/alerts")
    rid = alert_id(page, "Daily Revenue Floor")
    for _ in range(2):
        click_and_wait(page, f"plus:{rid}")
        toast(page, "Alert rule updated")
