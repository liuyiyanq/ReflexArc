import asyncio
from types import SimpleNamespace

import pytest
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from reflexarc.executors.base import ExecRequest
from reflexarc.executors.gateway import ChatResult
from reflexarc.executors.jev import JevExecutor, candidate_actions, describe
from reflexarc.executors.page import evaluate_settled
from tests.test_dom_executor import PAGE


class ScriptedJev:
    """Returns scripted Jev choices in order and scripted text for chat; records received requests."""

    def __init__(self, decisions: list[dict[str, str]], texts: list[str]) -> None:
        self.decisions = list(decisions)
        self.texts = list(texts)
        self.requests: list[tuple[dict, dict]] = []
        self.prompts: list[str] = []

    async def system_one(self, role, state, questions):
        self.requests.append((state, questions))
        picks = self.decisions.pop(0)
        choices = {k: SimpleNamespace(choice=picks[k]) for k in questions}
        usage = ChatResult(text="", input_tokens=500, output_tokens=0, cost_usd=0.000021, latency_s=0.01)
        return SimpleNamespace(choices=choices), usage

    async def chat(self, role, messages, max_tokens=600, temperature=0.0):
        self.prompts.append(messages[-1]["content"])
        return ChatResult(text=self.texts.pop(0), input_tokens=100, output_tokens=5, cost_usd=0.00001, latency_s=0.01)


async def run_loop(gw, max_steps=8):
    async with async_playwright() as pw:
        try:
            browser = await pw.chromium.launch()
        except Exception as e:  # noqa: BLE001 Skip if Playwright browser is not installed locally
            pytest.skip(f"Playwright Chromium unavailable: {e}")
        page = await browser.new_page()
        await page.set_content(PAGE)
        result = await JevExecutor(gw)._loop(
            page, ExecRequest("Update email, disable SMS, select Shanghai, and save", max_steps, 60)
        )
        state = await page.evaluate(
            "[document.getElementById('email').value, document.getElementById('sms').checked,"
            " document.getElementById('city').value, document.getElementById('msg').textContent]"
        )
        await browser.close()
    return result, state


def test_loop_completes_subgoal() -> None:
    gw = ScriptedJev(
        decisions=[
            {"action": "type:0"},
            {"action": "uncheck:1"},
            {"action": "select:2"},
            {"option": "Shanghai"},
            {"action": "click:3"},
            {"action": "done"},
        ],
        texts=["“ops@example.com”", "Saved; email updated to ops@example.com"],
    )
    result, state = asyncio.run(run_loop(gw))
    assert result.status == "claimed_done"
    assert result.message == "Saved; email updated to ops@example.com"
    assert state == ["ops@example.com", False, "Shanghai", "Saved: ops@example.com"]
    assert [s.action for s in result.steps] == ["type", "uncheck", "select", "click"]
    assert result.cost.api_usd == pytest.approx(6 * 0.000021 + 2 * 0.00001)
    first_state, first_q = gw.requests[0]
    assert first_state["subgoal"] == "Update email, disable SMS, select Shanghai, and save"
    assert set(first_q["action"].criteria) == {"type:0", "uncheck:1", "select:2", "click:3", "done"}
    assert '"label": "Notification Email"' in first_q["action"].criteria["type:0"]
    assert set(gw.requests[3][1]["option"].criteria) == {"Beijing", "Shanghai"}
    assert "Now enter text into this input field" in gw.prompts[0]


def test_step_limit() -> None:
    gw = ScriptedJev(decisions=[{"action": "click:3"}] * 2, texts=[])
    result, _ = asyncio.run(run_loop(gw, max_steps=2))
    assert result.status == "step_limit"
    assert [s.ok for s in result.steps] == [True, True]


def test_describe() -> None:
    assert describe({"i": 3, "tag": "button", "text": "Ship"}) == '{"tag": "button", "text": "Ship"}'


def test_candidate_actions() -> None:
    controls = {
        "0": {"tag": "input", "type": "text", "label": "Note"},
        "1": {"tag": "input", "type": "checkbox", "checked": True},
        "2": {"tag": "input", "type": "radio", "checked": False},
        "3": {"tag": "input", "type": "radio", "checked": True},
        "4": {"tag": "select", "options": ["a"]},
        "5": {"tag": "button", "text": "Save"},
        "6": {"tag": "textarea"},
    }
    assert list(candidate_actions(controls)) == [
        "type:0",
        "uncheck:1",
        "check:2",
        "select:4",
        "click:5",
        "type:6",
        "done",
    ]


class NavigatingPage:
    """Raises the given error for the first fails evaluate calls to simulate an in-flight navigation after a click."""

    def __init__(self, fails: int, msg: str) -> None:
        self.fails, self.msg, self.calls, self.waits = fails, msg, 0, 0

    async def evaluate(self, js):
        self.calls += 1
        if self.calls <= self.fails:
            raise PlaywrightError(self.msg)
        return "ok"

    async def wait_for_load_state(self, state):
        self.waits += 1

    async def wait_for_timeout(self, ms):
        pass


@pytest.mark.parametrize(
    "fails, msg, want_calls, want_err",
    [
        (0, "", 1, False),
        (2, "Execution context was destroyed, most likely because of a navigation", 3, False),
        (3, "Execution context was destroyed, most likely because of a navigation", 3, True),
        (1, "Target page, context or browser has been closed", 1, True),
    ],
)
def test_evaluate_settled(fails, msg, want_calls, want_err) -> None:
    page = NavigatingPage(fails, msg)
    if want_err:
        with pytest.raises(PlaywrightError):
            asyncio.run(evaluate_settled(page, "1"))
    else:
        assert asyncio.run(evaluate_settled(page, "1")) == "ok"
    assert page.calls == want_calls
