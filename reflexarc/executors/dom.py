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

from playwright.async_api import Page, async_playwright

from reflexarc.data.schema import Cost, PrimitiveStep
from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard, add_cost
from reflexarc.executors.gateway import Gateway
from reflexarc.executors.page import SNAPSHOT_JS, act
from reflexarc.rollout.env_client import EnvHandle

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
