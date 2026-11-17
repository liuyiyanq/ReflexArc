"""内容管理各任务的标准答案脚本。

正文在 iframe 里，用 frame_locator 操作；封闭 Shadow DOM 组件按 window.__hitPoint 给出的坐标点击。
"""

from collections.abc import Callable

from playwright.sync_api import Page, expect

Golden = Callable[[Page, str], str | None]
GOLDEN: dict[str, Golden] = {}
TITLES = {
    1: "春季新品发布说明",
    2: "五一促销活动预告",
    3: "如何挑选一口好锅",
    5: "会员积分规则调整",
    6: "夏季清凉专场",
    7: "收纳技巧十则",
    8: "门店装修暂停营业通知",
    9: "新手泡茶指南",
    10: "618 大促招商说明",
    11: "供应链周报第 15 期",
    12: "旧版应用停止维护公告",
}


def golden(task_id: str) -> Callable[[Golden], Golden]:
    def register(fn: Golden) -> Golden:
        GOLDEN[task_id] = fn
        return fn

    return register


def open_edit(page: Page, base: str, article_id: int) -> None:
    page.goto(f"{base}/")
    page.get_by_role("row", name=TITLES[article_id]).get_by_role("link", name="编辑").click()
    page.wait_for_url(f"**/articles/{article_id}/edit")


def tap(page: Page, hit_id: str) -> None:
    """点击封闭 Shadow DOM 组件里的控件。"""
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


def save(page: Page, msg: str = "文章已保存") -> None:
    page.get_by_role("button", name="保存文章").click()
    expect(page.get_by_role("status")).to_have_text(msg)


@golden("cms.body.append_001")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 7)
    append_body(page, "欢迎留言分享你的收纳心得。")
    save(page)


@golden("cms.body.replace_002")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 12)
    page.frame_locator("#body-frame").get_by_role("button", name="清空正文").click()
    page.keyboard.type("旧版应用已于 7 月 1 日停止维护。")
    save(page)


@golden("cms.body.hr_003")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 3)
    page.frame_locator("#body-frame").get_by_role("button", name="插入分隔线").click()
    save(page)


@golden("cms.tags.add_004")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 9)
    add_tag(page, "入门")
    save(page)


@golden("cms.tags.remove_005")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 2)
    tap(page, "tags:remove:节日")
    save(page)


@golden("cms.tags.only_006")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 3)
    tap(page, "tags:remove:厨具")
    tap(page, "tags:remove:选购")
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
    pick_category(page, "行业动态")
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
    tap(page, "tags:remove:置顶")
    save(page)


@golden("cms.title.rename_012")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 9)
    page.get_by_label("标题").fill("新手泡茶入门指南")
    save(page)


@golden("cms.multi.publish_events_013")
def _(page: Page, base: str) -> None:
    page.goto(f"{base}/?status=draft")
    ids = [i for i, t in TITLES.items() if page.get_by_role("row", name=t).filter(has_text="活动").count()]
    for i in ids:
        open_edit(page, base, i)
        tap(page, "status:switch")
        save(page)


@golden("cms.multi.category_publish_014")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 10)
    pick_category(page, "行业动态")
    tap(page, "status:switch")
    save(page)


@golden("cms.multi.tag_body_015")
def _(page: Page, base: str) -> None:
    open_edit(page, base, 6)
    add_tag(page, "清凉")
    append_body(page, "活动最终解释权归本店所有。")
    save(page)


@golden("cms.create.draft_016")
def _(page: Page, base: str) -> None:
    page.get_by_role("link", name="写文章").first.click()
    page.get_by_label("标题").fill("端午节放假安排")
    pick_category(page, "活动")
    editor(page).click()
    page.keyboard.type("端午节期间正常发货。")
    save(page, "文章已创建")


@golden("cms.create.publish_017")
def _(page: Page, base: str) -> None:
    page.get_by_role("link", name="写文章").first.click()
    page.get_by_label("标题").fill("七月新品预告")
    add_tag(page, "新品")
    tap(page, "status:switch")
    save(page, "文章已创建")


@golden("cms.delete.article_018")
def _(page: Page, base: str) -> None:
    page.get_by_role("row", name=TITLES[12]).get_by_role("button", name="删除").click()
    page.locator("#confirm-modal").get_by_role("button", name="确定").click()
    expect(page.get_by_role("status")).to_have_text("文章已删除")


@golden("cms.info.event_date_019")
def _(page: Page, base: str) -> str:
    open_edit(page, base, 6)
    text = editor(page).inner_text()
    return text[text.index("将于") + 2 : text.index("开启")].strip()


@golden("cms.info.tag_count_020")
def _(page: Page, base: str) -> str:
    open_edit(page, base, 7)
    n = page.evaluate("() => document.querySelector('cms-tags input[type=hidden]').value.split(',').length")
    return f"{n} 个"
