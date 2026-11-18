import asyncio

import pytest
from playwright.async_api import async_playwright

from reflexarc.executors.base import ExecRequest
from reflexarc.executors.dom import DomExecutor, parse_action, render
from reflexarc.executors.gateway import ChatResult

PAGE = """<!doctype html><meta charset="utf-8"><title>设置</title>
<h1>店铺设置</h1>
<label for="email">通知邮箱</label><input id="email" value="old@example.com">
<label><input type="checkbox" id="sms" checked> 短信通知</label>
<select id="city"><option>北京</option><option>上海</option></select>
<button onclick="const v = document.getElementById('email').value;
  document.getElementById('msg').textContent = '已保存：' + v">保存</button>
<div id="msg"></div>
<input type="hidden" name="csrf" value="x">"""


class ScriptedGateway:
    """按顺序返回预设的模型输出，记录收到的提示词。"""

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
        except Exception as e:  # noqa: BLE001 本机没装 Playwright 浏览器时跳过
            pytest.skip(f"Playwright Chromium 不可用：{e}")
        page = await browser.new_page()
        await page.set_content(PAGE)
        result = await DomExecutor(gw)._loop(page, ExecRequest("改邮箱、关短信、选上海并保存", max_steps, 60))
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
        '{"op":"select","index":2,"text":"上海"}',
        '好的，下一步：{"op":"click","index":3}',
        '{"op":"done","answer":"已保存"}',
    ]
    result, state, gw = asyncio.run(run_loop(outputs))
    assert result.status == "claimed_done"
    assert result.message == "已保存"
    assert state == ["ops@example.com", False, "上海", "已保存：ops@example.com"]
    assert [s.action for s in result.steps] == ["type", "uncheck", "select", "click"]
    assert all(s.ok for s in result.steps)
    assert result.cost.input_tokens == 700 * 5
    assert result.cost.api_usd == pytest.approx(0.0005)
    first = gw.prompts[0]
    assert '"label": "通知邮箱"' in first and '"options": ["北京", "上海"]' in first
    assert "csrf" not in first, "隐藏输入框不进控件列表"
    assert '1. {"op": "type", "index": 0, "text": "ops@example.com"} -> 成功' in gw.prompts[1]


def test_loop_records_errors_and_step_limit() -> None:
    outputs = ["我觉得应该先点保存", '{"op":"click","index":99}', '{"op":"click","index":3}']
    result, _, gw = asyncio.run(run_loop(outputs, max_steps=3))
    assert result.status == "step_limit"
    assert [s.ok for s in result.steps] == [False, False, True]
    assert "输出无法解析" in gw.prompts[1]
    assert "失败：" in gw.prompts[2]


@pytest.mark.parametrize(
    "text, want",
    [
        ('{"op":"click","index":3}', {"op": "click", "index": 3}),
        ('```json\n{"op":"done","answer":"ok"}\n```', {"op": "done", "answer": "ok"}),
        ("没有动作", None),
        ('{"index":3}', None),
        ("{bad json}", None),
    ],
)
def test_parse_action(text, want) -> None:
    assert parse_action(text) == want


def test_render() -> None:
    snap = {
        "title": "订单",
        "url": "/orders",
        "text": "订单列表",
        "elements": [{"i": 0, "tag": "button", "text": "查询"}],
    }
    out = render("查询订单", [], snap)
    assert out.startswith("子目标：查询订单")
    assert "（无）" in out and '{"i": 0, "tag": "button", "text": "查询"}' in out
