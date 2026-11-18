"""jev 执行器：TypeSafe 的 Jev（System One）做“操作 + 控件编号”决策，文本小模型只负责生成要输入的文字和结论。

每一步把子目标、历史、页面文本作为 state，用一个 Choice 从“操作:控件编号”的候选里选下一步，或者选完成；
下拉框的选项也用 Choice 选。Jev 不生成文字，所以需要输入文字、写结论时调用文本小模型（jev_text 角色）。
页面快照和动作执行见 executors/page.py。
"""

import json
import time
from typing import Any

from playwright.async_api import Page, async_playwright
from typesafe_sdk import Choice

from reflexarc.data.schema import Cost, PrimitiveStep
from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard, add_cost
from reflexarc.executors.gateway import Gateway
from reflexarc.executors.page import SNAPSHOT_JS, act, evaluate_settled
from reflexarc.rollout.env_client import EnvHandle

# 单次请求里控件选项的上限：64k 上下文足够，控件太多时只保留前面的
MAX_CONTROLS = 150

DONE = "子目标已经完成，或者子目标要读取的信息已经显示在页面上，不需要再操作"
TEXT_INPUTS = {None, "text", "email", "search", "tel", "url", "number", "password", "date"}

CARD = ExecutorCard(
    name="jev",
    description=(
        "TypeSafe Jev 读页面文字和带编号的控件列表，按编号点击、输入、选择；"
        "决策约 0.5s 一步，很便宜，适合常规表单、表格、弹窗"
    ),
    weak_on=("iframe 内的控件", "Canvas 图表", "Shadow DOM 组件"),
    est_step_latency_s=1.2,
    est_step_cost_usd=0.00005,
)


class JevExecutor:
    name = "jev"
    card = CARD

    def __init__(self, gateway: Gateway, role: str = "jev", text_role: str = "jev_text") -> None:
        self.gateway = gateway
        self.role = role
        self.text_role = text_role

    async def run(self, req: ExecRequest, env: EnvHandle) -> ExecResult:
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(env.cdp_url)
            try:
                return await self._loop(browser.contexts[0].pages[0], req)
            finally:
                await browser.close()

    async def _loop(self, page: Page, req: ExecRequest) -> ExecResult:
        history: list[str] = []
        steps: list[PrimitiveStep] = []
        cost = Cost()
        for _ in range(req.max_steps):
            snap = await evaluate_settled(page, SNAPSHOT_JS)
            controls = {str(e["i"]): e for e in snap["elements"][:MAX_CONTROLS]}
            options = candidate_actions(controls)
            start = time.monotonic()
            resp, usage = await self.gateway.system_one(
                self.role,
                state(req.subgoal, history, snap),
                {"action": Choice(instructions="为了完成子目标，下一步应该执行哪个动作？", criteria=options)},
            )
            cost = add_cost(cost, usage.cost())
            picked = resp.choices["action"].choice
            if picked == "done":
                answer, c = await self.conclude(req.subgoal, snap)
                return ExecResult(status="claimed_done", message=answer, steps=steps, cost=add_cost(cost, c))
            op, idx = picked.split(":", 1)
            el = controls[idx]
            action: dict[str, Any] = {"op": op, "index": int(idx)}
            if op == "type":
                action["text"], c = await self.text_for(req.subgoal, el, history)
                cost = add_cost(cost, c)
            elif op == "select" and el.get("options"):
                sel, u = await self.gateway.system_one(
                    self.role,
                    state(req.subgoal, history, snap),
                    {
                        "option": Choice(
                            instructions=f"在下拉框“{el.get('label') or el.get('text', '')}”里应该选哪一项？",
                            criteria={o: o for o in dict.fromkeys(el["options"])},
                        )
                    },
                )
                cost = add_cost(cost, u.cost())
                action["text"] = sel.choices["option"].choice
            err = await act(page, action)
            steps.append(
                PrimitiveStep(
                    action=op,
                    target=idx,
                    text=action.get("text"),
                    latency_s=time.monotonic() - start,
                    ok=err is None,
                    error=err,
                )
            )
            effect = err or await page_effect(page, snap)
            desc = f"{op} {describe(el)}" + (f" 文字={action['text']!r}" if "text" in action else "")
            history.append(f"{len(history) + 1}. {desc} -> {effect}")
        return ExecResult(status="step_limit", message=f"{req.max_steps} 步内没有完成", steps=steps, cost=cost)

    async def text_for(self, subgoal: str, el: dict[str, Any], history: list[str]) -> tuple[str, Cost]:
        prompt = (
            f"子目标：{subgoal}\n已执行的动作：\n{chr(10).join(history) or '（无）'}\n"
            f"现在要在这个输入框里输入文字：{describe(el)}\n只输出要输入的文字本身，不要加引号或解释；"
            "子目标里给出了要输入的内容时原样照抄，不要自己添加句末标点。"
        )
        r = await self.gateway.chat(self.text_role, [{"role": "user", "content": prompt}], max_tokens=100)
        return r.text.strip().strip('"“”'), r.cost()

    async def conclude(self, subgoal: str, snap: dict[str, Any]) -> tuple[str, Cost]:
        prompt = (
            f"子目标：{subgoal}\n当前页面：{snap['title']}（{snap['url']}）\n页面文本：\n{snap['text']}\n\n"
            "用一句话给出这个子目标的结论；如果子目标要求读取信息，写出从页面上读到的内容。只输出结论。"
        )
        r = await self.gateway.chat(self.text_role, [{"role": "user", "content": prompt}], max_tokens=150)
        return r.text.strip(), r.cost()


async def page_effect(page: Page, before: dict[str, Any]) -> str:
    """动作的效果：页面有没有变化。重复点一个没有效果的控件是 Jev 最常见的卡住方式。"""
    js = "[location.pathname + location.search, document.body.innerText.slice(0, 2500)]"
    after = await evaluate_settled(page, js)
    if after[0] != before["url"]:
        return f"成功，页面跳转到 {after[0]}"
    if after[1] != before["text"]:
        return "成功，页面内容有变化"
    return "执行了，但页面没有任何变化"


def candidate_actions(controls: dict[str, dict[str, Any]]) -> dict[str, str]:
    """按控件类型生成候选动作“操作:编号”，让 Jev 一次选出操作和控件，二者不会对不上。"""
    out: dict[str, str] = {}
    for k, e in controls.items():
        tag, typ, desc = e.get("tag"), e.get("type"), describe(e)
        if tag == "textarea" or (tag == "input" and typ in TEXT_INPUTS):
            out[f"type:{k}"] = f"在这个输入框里输入文字（会先清空原内容）：{desc}"
        elif tag == "select":
            out[f"select:{k}"] = f"在这个下拉框里选一个选项：{desc}"
        elif typ == "checkbox":
            op, verb = ("uncheck", "取消勾选") if e.get("checked") else ("check", "勾选")
            out[f"{op}:{k}"] = f"{verb}这个复选框：{desc}"
        elif typ == "radio":
            if not e.get("checked"):
                out[f"check:{k}"] = f"选中这个单选项：{desc}"
        else:
            out[f"click:{k}"] = f"点击这个控件：{desc}"
    out["done"] = DONE
    return out


def state(subgoal: str, history: list[str], snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "子目标": subgoal,
        "已执行的动作": history or ["（无）"],
        "当前页面": {"标题": snap["title"], "地址": snap["url"], "页面文本": snap["text"]},
    }


def describe(el: dict[str, Any]) -> str:
    """控件的描述作为 Choice 的选项说明，Jev 据此区分控件。"""
    return json.dumps({k: v for k, v in el.items() if k != "i"}, ensure_ascii=False)
