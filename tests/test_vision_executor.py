import asyncio

import grpc
import pytest

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecRequest
from reflexarc.executors.gateway import ChatResult, GatewayConfig, Platform, Role
from reflexarc.executors.vision import VisionAction, VisionExecutor, parse_action, smart_resize, to_screenshot_px

W, H, SCALE = 768, 480, 1280 / 768


@pytest.mark.parametrize(
    "text, want",
    [
        (
            "Thought: Click submit\nAction: click(start_box='<|box_start|>(378,238)<|box_end|>')",
            VisionAction("click", 378, 238),
        ),
        ("Action: click(x=500, y=250)", VisionAction("click", 500, 250)),
        ("Action: click(100, 200, 300, 400)", VisionAction("click", 200, 300)),
        ("<point>12 34</point>", VisionAction("click", 12, 34)),
        ("Action: type(content='blue mug\\n')", VisionAction("type", text="blue mug\n")),
        ('Action: type("ops@example.com")', VisionAction("type", text="ops@example.com")),
        ("Action: hotkey(key='enter')", VisionAction("key", text="enter")),
        ("Action: scroll(start_box='(400,300)', direction='down')", VisionAction("scroll", 400, 300, "down")),
        ('Action: scroll(500, 500, "up")', VisionAction("scroll", 500, 500, "up")),
        ("Action: wait()", VisionAction("wait")),
        ("Action: finished(content='September highest')", VisionAction("finished", text="September highest")),
        ('Action: finished("Done")', VisionAction("finished", text="Done")),
        ("I don't know", None),
    ],
)
def test_parse_action(text, want) -> None:
    assert parse_action(text) == want


def test_coordinate_systems() -> None:
    rh, rw = smart_resize(H, W)
    assert (rh, rw) == (476, 756)
    assert to_screenshot_px(rw / 2, rh / 2, "uitars", W, H) == pytest.approx((384, 240))
    assert to_screenshot_px(500, 500, "norm1000", W, H) == pytest.approx((384, 240))
    assert to_screenshot_px(384, 240, "pixel", W, H) == (384, 240)


def gateway_cfg(coord: str) -> GatewayConfig:
    return GatewayConfig(
        platforms={"or": Platform(name="or", base_url="x", api_key_env="K")},
        roles={"vision": Role(name="vision", platform="or", model="m", coord=coord)},
    )


class ScriptedGateway:
    def __init__(self, coord: str, outputs: list[str]) -> None:
        self.cfg = gateway_cfg(coord)
        self.outputs = list(outputs)
        self.messages = []

    async def chat(self, role, messages, max_tokens=600, temperature=0.0):
        self.messages.append(messages)
        return ChatResult(text=self.outputs.pop(0), input_tokens=500, output_tokens=30, cost_usd=0.0002, latency_s=0.01)


class FakeEnv:
    def __init__(self, invalid_keys: set[str] = frozenset()) -> None:
        self.steps: list[pb.Action] = []
        self.invalid_keys = invalid_keys

    async def observe(self):
        return pb.Observation(screenshot=b"\x89PNG", screenshot_width=W, screenshot_height=H, screenshot_scale=SCALE)

    async def step(self, action: pb.Action):
        if action.HasField("key") and action.key.key in self.invalid_keys:
            raise grpc.aio.AioRpcError(grpc.StatusCode.INVALID_ARGUMENT, None, None, details="unknown key")
        self.steps.append(action)


def test_run_uitars() -> None:
    gw = ScriptedGateway(
        "uitars",
        [
            "Thought: Click input\nAction: click(start_box='(378,238)')",
            "Action: type(content='blue\\n')",
            "Action: scroll(start_box='(378,238)', direction='down')",
            "Action: finished(content='Done')",
        ],
    )
    env = FakeEnv()
    r = asyncio.run(VisionExecutor(gw, full_res=False).run(ExecRequest("Search blue", 6, 60), env))
    assert r.status == "claimed_done" and r.message == "Done"
    assert [s.action for s in r.steps] == ["click", "type", "scroll"]
    click = env.steps[0].click
    assert (click.x, click.y) == pytest.approx((378 / 756 * W * SCALE, 238 / 476 * H * SCALE))
    assert env.steps[1].type.text == "blue"
    assert env.steps[2].key.key == "Enter", "press Enter after typing text ending with newline"
    assert env.steps[3].scroll.delta_y == 500
    assert r.cost.api_usd == pytest.approx(0.0008)
    first = gw.messages[0][0]["content"]
    assert first[0]["text"].startswith("You are a GUI agent.") and first[1]["image_url"]["url"].startswith(
        "data:image/png"
    )
    assert "1. click(378,238)" in gw.messages[1][0]["content"][0]["text"]


def test_run_norm1000_with_errors() -> None:
    gw = ScriptedGateway("norm1000", ["just chatting", 'Action: hotkey("f13")', "Action: click(500, 500)"])
    env = FakeEnv(invalid_keys={"f13"})
    r = asyncio.run(VisionExecutor(gw, full_res=False).run(ExecRequest("Click center", 3, 60), env))
    assert r.status == "step_limit"
    assert [(s.action, s.ok) for s in r.steps] == [("invalid", False), ("key", False), ("click", True)]
    assert (env.steps[0].click.x, env.steps[0].click.y) == pytest.approx((640, 400))
    assert "normalized coordinates from 0 to 1000" in gw.messages[0][0]["content"][0]["text"]
    assert "Failed: unknown key" in gw.messages[2][0]["content"][0]["text"]
