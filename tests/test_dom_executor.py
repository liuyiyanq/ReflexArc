import asyncio

import pytest
from playwright.async_api import async_playwright

from reflexarc.executors.base import ExecRequest
from reflexarc.executors.dom import DomExecutor, parse_action, render
from reflexarc.executors.gateway import ChatResult

PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Settings</title>
<h1>Store Settings</h1>
<label for="email">Notification Email</label><input id="email" value="old@example.com">
<label><input type="checkbox" id="sms" checked> SMS Notifications</label>
<select id="city"><option>Beijing</option><option>Shanghai</option></select>
<button onclick="const v = document.getElementById('email').value;
  document.getElementById('msg').textContent = 'Saved: ' + v">Save</button>
<div id="msg"></div>
<input type="hidden" name="csrf" value="x">"""


class ScriptedGateway:
    """Returns scripted model outputs in order and records received prompts."""

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = list(outputs)
        self.prompts: list[str] = []

    async def chat(self, role, messages, max_tokens=600, temperature=0.0):
        self.prompts.append(messages[-1]["content"])
        return ChatResult(text=self.outputs.pop(0), input_tokens=700, output_tokens=15, cost_usd=0.0001, latency_s=0.01)


async def run_loop(outputs: list[str], max_steps: int = 8):
    gw = ScriptedGateway(outputs)
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Exception as e:  # noqa: BLE001 Skip if Playwright browser is not installed locally
            pytest.skip(f"Playwright Chromium unavailable: {e}")
        page = await browser.new_page()
        await page.set_content(PAGE)
        result = await DomExecutor(gw)._loop(
            page, ExecRequest("Update email, disable SMS, select Shanghai, and save", max_steps, 60)
        )
        state = await page.evaluate(
            "[document.getElementById('email').value, document.getElementById('sms').checked,"
            " document.getElementById('city').value, document.getElementById('msg').textContent]"
        )
        await browser.close()
    return result, state, gw


def test_loop_completes_subgoal() -> None:
    outputs = [
        '{"op":"type","index":0,"text":"ops@example.com"}',
        '{"op":"uncheck","index":1}',
        '{"op":"select","index":2,"text":"Shanghai"}',
        'Okay, next step: {"op":"click","index":3}',
        '{"op":"done","answer":"Saved"}',
    ]
    result, state, gw = asyncio.run(run_loop(outputs))
    assert result.status == "claimed_done"
    assert result.message == "Saved"
    assert state == ["ops@example.com", False, "Shanghai", "Saved: ops@example.com"]
    assert [s.action for s in result.steps] == ["type", "uncheck", "select", "click"]
    assert all(s.ok for s in result.steps)
    assert result.cost.input_tokens == 700 * 5
    assert result.cost.api_usd == pytest.approx(0.0005)
    first = gw.prompts[0]
    assert '"label": "Notification Email"' in first and '"options": ["Beijing", "Shanghai"]' in first
    assert "csrf" not in first, "hidden inputs are excluded from the control list"
    assert '1. {"op": "type", "index": 0, "text": "ops@example.com"} -> ok' in gw.prompts[1]


def test_loop_records_errors_and_step_limit() -> None:
    outputs = ["I think I should click Save first", '{"op":"click","index":99}', '{"op":"click","index":3}']
    result, _, gw = asyncio.run(run_loop(outputs, max_steps=3))
    assert result.status == "step_limit"
    assert [s.ok for s in result.steps] == [False, False, True]
    assert "Unparseable output" in gw.prompts[1]
    assert "Failed:" in gw.prompts[2]


@pytest.mark.parametrize(
    "text, want",
    [
        ('{"op":"click","index":3}', {"op": "click", "index": 3}),
        ('```json\n{"op":"done","answer":"ok"}\n```', {"op": "done", "answer": "ok"}),
        ("no action", None),
        ('{"index":3}', None),
        ("{bad json}", None),
    ],
)
def test_parse_action(text, want) -> None:
    assert parse_action(text) == want


def test_render() -> None:
    snap = {
        "title": "Orders",
        "url": "/orders",
        "text": "Order list",
        "elements": [{"i": 0, "tag": "button", "text": "Search"}],
    }
    out = render("Search orders", [], snap)
    assert out.startswith("Subgoal: Search orders")
    assert "(none)" in out and '{"i": 0, "tag": "button", "text": "Search"}' in out
