"""jev executor: TypeSafe Jev (System One) chooses "op + control index"; a small text model handles typing/conclusions.

At each step, passes subgoal, history, and page text as state and uses a Choice over "op:control_index" (plus done);
dropdown options also use Choice. Since Jev does not generate free text, a small text model (jev_text) types/concludes.
See executors/page.py for page snapshots and action execution.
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

# Max control options per request: 64k context is plenty, keep the first N if there are too many controls
MAX_CONTROLS = 150

DONE = (
    "The subgoal is already complete, or the requested information is already visible on the page "
    "and no further action is needed"
)
TEXT_INPUTS = {None, "text", "email", "search", "tel", "url", "number", "password", "date"}

CARD = ExecutorCard(
    name="jev",
    description=(
        "TypeSafe Jev reads page text and numbered controls to click, type, and select by index; "
        "~0.5s per decision and very cheap, well suited for standard forms, tables, and modals"
    ),
    weak_on=("controls inside iframes", "Canvas charts", "Shadow DOM components"),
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
                {
                    "action": Choice(
                        instructions="Which action should be performed next to complete the subgoal?", criteria=options
                    )
                },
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
                            instructions=(
                                "Which option should be selected in the dropdown "
                                f'"{el.get("label") or el.get("text", "")}"?'
                            ),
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
            desc = f"{op} {describe(el)}" + (f" text={action['text']!r}" if "text" in action else "")
            history.append(f"{len(history) + 1}. {desc} -> {effect}")
        return ExecResult(
            status="step_limit", message=f"Not completed within {req.max_steps} steps", steps=steps, cost=cost
        )

    async def text_for(self, subgoal: str, el: dict[str, Any], history: list[str]) -> tuple[str, Cost]:
        prompt = (
            f"Subgoal: {subgoal}\nActions taken:\n{chr(10).join(history) or '(none)'}\n"
            f"Now enter text into this input field: {describe(el)}\n"
            "Output only the exact text to type, with no quotes or explanation; "
            "if the subgoal specifies the exact content to enter, copy it verbatim without adding trailing punctuation."
        )
        r = await self.gateway.chat(self.text_role, [{"role": "user", "content": prompt}], max_tokens=100)
        return r.text.strip().strip('"“”'), r.cost()

    async def conclude(self, subgoal: str, snap: dict[str, Any]) -> tuple[str, Cost]:
        prompt = (
            f"Subgoal: {subgoal}\nCurrent page: {snap['title']} ({snap['url']})\nPage text:\n{snap['text']}\n\n"
            "Summarize the outcome of this subgoal in one sentence; if the subgoal asks to read information, "
            "state what was read from the page. Output only the conclusion."
        )
        r = await self.gateway.chat(self.text_role, [{"role": "user", "content": prompt}], max_tokens=150)
        return r.text.strip(), r.cost()


async def page_effect(page: Page, before: dict[str, Any]) -> str:
    """Effect of the action: whether the page changed. Clicking a no-op control repeatedly is how Jev usually stalls."""
    js = "[location.pathname + location.search, document.body.innerText.slice(0, 2500)]"
    after = await evaluate_settled(page, js)
    if after[0] != before["url"]:
        return f"ok, page navigated to {after[0]}"
    if after[1] != before["text"]:
        return "ok, page content changed"
    return "executed, but nothing on the page changed"


def candidate_actions(controls: dict[str, dict[str, Any]]) -> dict[str, str]:
    """Generate "op:index" candidate actions by control type so Jev picks op and control together without mismatch."""
    out: dict[str, str] = {}
    for k, e in controls.items():
        tag, typ, desc = e.get("tag"), e.get("type"), describe(e)
        if tag == "textarea" or (tag == "input" and typ in TEXT_INPUTS):
            out[f"type:{k}"] = f"Type text into this input (clears existing content first): {desc}"
        elif tag == "select":
            out[f"select:{k}"] = f"Select an option from this dropdown: {desc}"
        elif typ == "checkbox":
            op, verb = ("uncheck", "Uncheck") if e.get("checked") else ("check", "Check")
            out[f"{op}:{k}"] = f"{verb} this checkbox: {desc}"
        elif typ == "radio":
            if not e.get("checked"):
                out[f"check:{k}"] = f"Select this radio button: {desc}"
        else:
            out[f"click:{k}"] = f"Click this control: {desc}"
    out["done"] = DONE
    return out


def state(subgoal: str, history: list[str], snap: dict[str, Any]) -> dict[str, Any]:
    return {
        "subgoal": subgoal,
        "actions_taken": history or ["(none)"],
        "current_page": {"title": snap["title"], "url": snap["url"], "page_text": snap["text"]},
    }


def describe(el: dict[str, Any]) -> str:
    """Control description used as a Choice option label so Jev can tell controls apart."""
    return json.dumps({k: v for k, v in el.items() if k != "i"}, ensure_ascii=False)
