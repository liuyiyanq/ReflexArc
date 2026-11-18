"""DOM 类执行器共用的页面工具：给可见的可交互控件编号并读取页面文本，按编号执行动作。"""

from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

PAGE_TEXT_CHARS = 2500
ACTION_TIMEOUT_MS = 3000
SETTLE_MS = 400

SNAPSHOT_JS = r"""
() => {
  document.querySelectorAll('[data-ai-idx]').forEach(e => e.removeAttribute('data-ai-idx'));
  const sel = 'a,button,input,select,textarea,[role=button],[role=link],[role=checkbox],[role=tab],[onclick]';
  const out = []; let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(), st = getComputedStyle(el);
    if (r.width === 0 || r.height === 0 || st.visibility === 'hidden' || st.display === 'none') continue;
    if (el.type === 'hidden' || el.disabled) continue;
    el.setAttribute('data-ai-idx', i);
    let label = '';
    if (el.labels && el.labels.length) label = el.labels[0].innerText.trim();
    if (!label && el.closest('label')) label = el.closest('label').innerText.trim();
    const row = el.closest('tr, li');
    const d = {i, tag: el.tagName.toLowerCase()};
    if (el.tagName === 'INPUT' && el.type) d.type = el.type;
    const raw = el.innerText || el.value || el.placeholder || el.getAttribute('aria-label') || '';
    const text = raw.trim().slice(0, 40);
    if (text) d.text = text;
    if (label && label !== text) d.label = label.slice(0, 40);
    if (row) d.row = row.innerText.replace(/\s+/g, ' ').slice(0, 80);
    if (el.type === 'checkbox' || el.type === 'radio') {
      d.checked = el.checked;
      if (el.value && el.value !== 'on') d.value = el.value;
    }
    if (el.tagName === 'SELECT') {
      d.options = [...el.options].map(o => o.text);
      d.selected = el.options[el.selectedIndex]?.text;
    }
    out.push(d); i++;
  }
  return {url: location.pathname + location.search, title: document.title,
          text: document.body.innerText.slice(0, __TEXT_CHARS__), elements: out};
}
""".replace("__TEXT_CHARS__", str(PAGE_TEXT_CHARS))


async def evaluate_settled(page: Page, js: str, attempts: int = 3) -> Any:
    """执行页面脚本；点击触发的跳转还没结束时脚本会因执行上下文被销毁而失败，等新页面加载完再试。"""
    for i in range(attempts):
        try:
            return await page.evaluate(js)
        except PlaywrightError as e:
            if "context was destroyed" not in str(e) or i == attempts - 1:
                raise
            await page.wait_for_load_state("domcontentloaded")
            await page.wait_for_timeout(SETTLE_MS)


async def act(page: Page, a: dict[str, Any]) -> str | None:
    """执行一个动作，返回错误描述；成功返回 None。"""
    loc = page.locator(f'[data-ai-idx="{a.get("index")}"]')
    op = a.get("op")
    try:
        if op == "click":
            await loc.click(timeout=ACTION_TIMEOUT_MS)
        elif op == "type":
            await loc.fill(str(a.get("text", "")), timeout=ACTION_TIMEOUT_MS)
        elif op == "select":
            await loc.select_option(label=str(a.get("text", "")), timeout=ACTION_TIMEOUT_MS)
        elif op == "check":
            await loc.check(timeout=ACTION_TIMEOUT_MS)
        elif op == "uncheck":
            await loc.uncheck(timeout=ACTION_TIMEOUT_MS)
        else:
            return f"未知动作 {op}"
        await page.wait_for_load_state("domcontentloaded")
        await page.wait_for_timeout(SETTLE_MS)
    except PlaywrightError as e:
        return f"失败：{str(e).splitlines()[0][:120]}"
    return None
