"""DOM executor (deprecated): custom "op + control index" executor with the same action space as Jev.

Deprecated: jev (reflexarc/executors/jev.py) is the standard fast executor; no longer used in training or eval.
Kept only as a temporary fallback when Jev is unavailable; do not use in new data collection, baselines, or training.

At each step, reads visible page text and a numbered list of interactive controls (no screenshot),
and the model outputs one JSON action (click / type / select / check / uncheck / done) until done or step_limit.
Connects directly to the sandbox browser via cdp_url, operating on the same page observed by envd.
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

SYSTEM = """You are a web action executor. At each step, you will see the page's visible text and a numbered list of \
interactive controls; output one action for the next step.
Output only a single line of JSON, with no other text. Available actions:
{"op":"click","index":n}
{"op":"type","index":n,"text":"text to enter"}      (clears the input first)
{"op":"select","index":n,"text":"option text"}
{"op":"check","index":n} / {"op":"uncheck","index":n}
{"op":"done","answer":"brief summary after completing the subgoal; \
if the subgoal asks to read information, include the retrieved content"}
Rules: perform only one action at a time; you will receive the updated page state after each action; \
output done only after confirming the subgoal is complete;
if the subgoal cannot be completed, output done and explain why in answer."""

CARD = ExecutorCard(
    name="dom",
    description=(
        "Reads page text and numbered controls to click, type, and select by index; "
        "fast and cheap, well suited for standard forms, tables, and modals"
    ),
    weak_on=("controls inside iframes", "Canvas charts", "Shadow DOM components"),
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
                # Disconnect CDP only; the browser is owned by envd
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
                history.append(f"{len(history) + 1}. Unparseable output: {r.text[:80]}")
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
            history.append(f"{len(history) + 1}. {json.dumps(action, ensure_ascii=False)} -> {err or 'ok'}")
        return ExecResult(
            status="step_limit", message=f"Not completed within {req.max_steps} steps", steps=steps, cost=cost
        )


def render(subgoal: str, history: list[str], snap: dict[str, Any]) -> str:
    elements = "\n".join(json.dumps(e, ensure_ascii=False) for e in snap["elements"])
    return (
        f"Subgoal: {subgoal}\n\nActions taken:\n{chr(10).join(history) or '(none)'}\n\n"
        f"Current page: {snap['title']} ({snap['url']})\n"
        f"Page text:\n{snap['text']}\n\nInteractive controls:\n{elements}"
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
