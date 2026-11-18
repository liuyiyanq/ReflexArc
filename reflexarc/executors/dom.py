"""DOM 执行器（已废弃）：自研的“操作 + 控件编号”执行器，动作空间与 Jev 相同。

已废弃：快执行器统一用 jev（reflexarc/executors/jev.py），训练和评测都不再使用本执行器。
代码保留，只在 Jev 不可用时临时兜底，不要在新的采集、基线或训练里引用。

每一步读取页面可见文本和带编号的可交互控件列表（不传截图），模型只输出一个 JSON 动作
（click / type / select / check / uncheck / done），执行后进入下一步，直到 done 或达到步数上限。
通过 cdp_url 直连沙箱浏览器，操作的是 envd 观测的同一个页面。
"""

import json
import re
import time
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright

from reflexarc.data.schema import Cost, PrimitiveStep
from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard
from reflexarc.executors.gateway import Gateway
from reflexarc.rollout.env_client import EnvHandle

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

SYSTEM = """你是一个网页操作执行器。每一步你会看到页面的可见文本和带编号的可交互控件列表，输出下一步的一个动作。
只输出一行 JSON，不要输出其他内容。可用动作：
{"op":"click","index":n}
{"op":"type","index":n,"text":"要输入的文字"}      （会先清空输入框）
{"op":"select","index":n,"text":"选项文字"}
{"op":"check","index":n} / {"op":"uncheck","index":n}
{"op":"done","answer":"子目标完成后的简短结论；子目标要求读取信息时写出读到的内容"}
规则：一次只做一个动作；动作完成后会给你新的页面状态；确认子目标已经完成后再输出 done；
如果子目标无法完成，输出 done 并在 answer 里说明原因。"""

CARD = ExecutorCard(
    name="dom",
    description="读页面文字和带编号的控件列表，按编号点击、输入、选择；快且便宜，适合常规表单、表格、弹窗",
    weak_on=("iframe 内的控件", "Canvas 图表", "Shadow DOM 组件"),
    est_step_latency_s=1.5,
    est_step_cost_usd=0.0001,
)


class DomExecutor:
    name = "dom"
    card = CARD

    def __init__(self, gateway: Gateway, role: str = "dom") -> None:
        self.gateway = gateway
        self.role = role

    async def run(self, req: ExecRequest, env: EnvHandle) -> ExecResult:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(env.cdp_url)
            try:
                page = browser.contexts[0].pages[0]
                return await self._loop(page, req)
            finally:
                # 只断开 CDP 连接，浏览器属于 envd
                await browser.close()

    async def _loop(self, page: Page, req: ExecRequest) -> ExecResult:
        history: list[str] = []
        steps: list[PrimitiveStep] = []
        cost = Cost()
        for _ in range(req.max_steps):
            snap = await page.evaluate(SNAPSHOT_JS)
            r = await self.gateway.chat(
                self.role,
                [
                    {"role": "system", "content": SYSTEM},
                    {"role": "user", "content": render(req.subgoal, history, snap)},
                ],
                max_tokens=200,
            )
            cost = add_cost(cost, r.cost())
            action = parse_action(r.text)
            if action is None:
                history.append(f"{len(history) + 1}. 输出无法解析：{r.text[:80]}")
                steps.append(PrimitiveStep(action="invalid", ok=False, error=r.text[:200], latency_s=r.latency_s))
                continue
            if action.get("op") == "done":
                return ExecResult(status="claimed_done", message=str(action.get("answer", "")), steps=steps, cost=cost)
            start = time.monotonic()
            err = await act(page, action)
            steps.append(
                PrimitiveStep(
                    action=str(action.get("op")),
                    target=str(action.get("index")),
                    text=action.get("text"),
                    latency_s=time.monotonic() - start + r.latency_s,
                    ok=err is None,
                    error=err,
                )
            )
            history.append(f"{len(history) + 1}. {json.dumps(action, ensure_ascii=False)} -> {err or '成功'}")
        return ExecResult(status="step_limit", message=f"{req.max_steps} 步内没有完成", steps=steps, cost=cost)


def render(subgoal: str, history: list[str], snap: dict[str, Any]) -> str:
    elements = "\n".join(json.dumps(e, ensure_ascii=False) for e in snap["elements"])
    return (
        f"子目标：{subgoal}\n\n已执行的动作：\n{chr(10).join(history) or '（无）'}\n\n"
        f"当前页面：{snap['title']}（{snap['url']}）\n页面文本：\n{snap['text']}\n\n可交互控件：\n{elements}"
    )


def parse_action(text: str) -> dict[str, Any] | None:
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    return obj if isinstance(obj, dict) and isinstance(obj.get("op"), str) else None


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


def add_cost(a: Cost, b: Cost) -> Cost:
    return Cost(
        api_usd=a.api_usd + b.api_usd,
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        gpu_s=a.gpu_s + b.gpu_s,
    )
