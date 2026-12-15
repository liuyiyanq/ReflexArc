"""Vision executor: outputs coordinate actions from screenshots via envd Step; handles iframes, Canvas, Shadow DOM.

Coordinate system per model config (Role.coord):
  uitars   UI-TARS: pixels in the model's smart_resize (multiple of 28) input image
  norm1000 0-1000 normalized coordinates (seed-2.0-mini, Qwen3-VL, qwen3.5-flash)
  pixel    screenshot pixels (GLM family)
Coordinates are converted to screenshot pixels and multiplied by Observation.screenshot_scale for page CSS pixels.
"""

import base64
import math
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

import grpc
from playwright.async_api import async_playwright

from reflexarc.data.schema import Cost, PrimitiveStep
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard, add_cost
from reflexarc.executors.gateway import Gateway
from reflexarc.rollout.env_client import EnvHandle

SCROLL_PX = 500

UITARS_PROMPT = """You are a GUI agent. You are given a task and your action history, with screenshots. \
You need to perform the next action to complete the task.

## Output Format
```
Thought: ...
Action: ...
```

## Action Space
click(start_box='<|box_start|>(x1,y1)<|box_end|>')
type(content='')
hotkey(key='')
scroll(start_box='<|box_start|>(x1,y1)<|box_end|>', direction='down or up or right or left')
wait()
finished(content='xxx')

## Note
- Use English in `Thought` part.
- Write a small plan and finally summarize your next action (with its target element) in one sentence in `Thought` part.

## User Instruction
{instruction}
"""

COORD_HINT = {
    "norm1000": (
        "x and y are normalized coordinates from 0 to 1000, with (0, 0) at top-left and (1000, 1000) at bottom-right"
    ),
    "pixel": "x and y are pixel coordinates on the screenshot (width {w}, height {h})",
}

GENERIC_PROMPT = """You are a GUI agent. Complete the subgoal based on the screenshot, performing one action at a time.
Output format (two lines):
Thought: one sentence describing which element you will interact with
Action: one of the following actions
  click(x, y)              {coord}
  type("text")             type text into the currently focused input (click the input first)
  hotkey("enter")          press a key
  scroll(x, y, "down")     scroll at (x, y), direction up / down
  finished("summary")      output when the subgoal is complete, stating the retrieved info or outcome
Subgoal: {instruction}
"""

CARD = ExecutorCard(
    name="vision",
    description=(
        "Clicks, types, and scrolls by coordinates from screenshots; handles iframes, Canvas charts, "
        "and Shadow DOM components, but is slower and more expensive than jev"
    ),
    est_step_latency_s=3.0,
    est_step_cost_usd=0.0003,
)


@dataclass
class VisionAction:
    op: str
    x: float | None = None
    y: float | None = None
    text: str = ""


def smart_resize(h: int, w: int, factor: int = 28, min_px: int = 100 * 28 * 28, max_px: int = 16384 * 28 * 28):
    """Qwen2-VL image resizing rule: round sides to multiples of factor with pixel count in [min_px, max_px]."""
    hb, wb = max(factor, round(h / factor) * factor), max(factor, round(w / factor) * factor)
    if hb * wb > max_px:
        beta = math.sqrt(h * w / max_px)
        hb, wb = math.floor(h / beta / factor) * factor, math.floor(w / beta / factor) * factor
    elif hb * wb < min_px:
        beta = math.sqrt(min_px / (h * w))
        hb, wb = math.ceil(h * beta / factor) * factor, math.ceil(w * beta / factor) * factor
    return hb, wb


def to_screenshot_px(x: float, y: float, coord: str, w: int, h: int) -> tuple[float, float]:
    if coord == "uitars":
        rh, rw = smart_resize(h, w)
        return x / rw * w, y / rh * h
    if coord == "norm1000":
        return x / 1000 * w, y / 1000 * h
    return x, y


_NUM = re.compile(r"-?\d+(?:\.\d+)?")


def parse_action(text: str) -> VisionAction | None:
    """Parse the last Action in model output; supports UI-TARS start_box, <point>, and plain click(x, y) syntax."""
    action = text.split("Action:")[-1].strip() if "Action:" in text else text.strip()
    if m := re.search(r"finished\((?:content=)?['\"]?(.*?)['\"]?\)\s*$", action, re.S):
        return VisionAction(op="finished", text=m.group(1))
    if re.search(r"\bwait\(\)", action):
        return VisionAction(op="wait")
    if m := re.search(r"type\((?:content=)?(['\"])(.*?)\1\)", action, re.S):
        return VisionAction(op="type", text=m.group(2).replace("\\n", "\n"))
    if m := re.search(r"(?:hotkey|press)\((?:key=)?['\"](.*?)['\"]\)", action):
        return VisionAction(op="key", text=m.group(1))
    if m := re.search(r"scroll\((.*)\)", action, re.S):
        nums = _NUM.findall(m.group(1))
        direction = re.search(r"\b(up|down|left|right)\b", m.group(1))
        if len(nums) >= 2 and direction:
            return VisionAction(op="scroll", x=float(nums[0]), y=float(nums[1]), text=direction.group(1))
    if m := (re.search(r"click\((.*)\)", action, re.S) or re.search(r"<point>([^<]*)</point>", action)):
        nums = _NUM.findall(m.group(1))
        if len(nums) >= 2:
            # When given a bounding box (x1,y1,x2,y2), use its center
            if len(nums) >= 4:
                return VisionAction(
                    op="click", x=(float(nums[0]) + float(nums[2])) / 2, y=(float(nums[1]) + float(nums[3])) / 2
                )
            return VisionAction(op="click", x=float(nums[0]), y=float(nums[1]))
    return None


KEY_NAMES = {
    "enter": "Enter",
    "tab": "Tab",
    "esc": "Escape",
    "escape": "Escape",
    "backspace": "Backspace",
    "space": "Space",
    "pagedown": "PageDown",
    "pageup": "PageUp",
}


class VisionExecutor:
    name = "vision"
    card = CARD

    def __init__(self, gateway: Gateway, role: str = "vision", full_res: bool = True) -> None:
        self.gateway = gateway
        self.role = role
        self.coord = gateway.cfg.roles[role].coord or "norm1000"
        # Planner observation screenshots are only 768px wide;
        # capture full-resolution screenshots over CDP for more accurate vision grounding
        self.full_res = full_res

    def prompt(self, subgoal: str, w: int, h: int) -> str:
        if self.coord == "uitars":
            return UITARS_PROMPT.format(instruction=subgoal)
        return GENERIC_PROMPT.format(instruction=subgoal, coord=COORD_HINT[self.coord].format(w=w, h=h))

    async def run(self, req: ExecRequest, env: EnvHandle) -> ExecResult:
        if not self.full_res:
            return await self._loop(req, env, env.observe)
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(env.cdp_url)
            try:
                page = browser.contexts[0].pages[0]

                async def shoot() -> pb.Observation:
                    png = await page.screenshot()
                    w, h = await page.evaluate("[window.innerWidth, window.innerHeight]")
                    return pb.Observation(screenshot=png, screenshot_width=w, screenshot_height=h, screenshot_scale=1.0)

                return await self._loop(req, env, shoot)
            finally:
                await browser.close()

    async def _loop(
        self, req: ExecRequest, env: EnvHandle, screenshot: Callable[[], Awaitable[pb.Observation]]
    ) -> ExecResult:
        history: list[str] = []
        steps: list[PrimitiveStep] = []
        cost = Cost()
        for _ in range(req.max_steps):
            obs = await screenshot()
            w, h = obs.screenshot_width, obs.screenshot_height
            text = self.prompt(req.subgoal, w, h)
            if history:
                text += "\nActions taken:\n" + "\n".join(history)
            image = "data:image/png;base64," + base64.b64encode(obs.screenshot).decode()
            r = await self.gateway.chat(
                self.role,
                [
                    {
                        "role": "user",
                        "content": [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": image}}],
                    }
                ],
                max_tokens=400,
            )
            cost = add_cost(cost, r.cost())
            a = parse_action(r.text)
            if a is None:
                history.append(f"{len(history) + 1}. Unparseable output")
                steps.append(PrimitiveStep(action="invalid", ok=False, error=r.text[:200], latency_s=r.latency_s))
                continue
            if a.op == "finished":
                return ExecResult(status="claimed_done", message=a.text, steps=steps, cost=cost)
            start = time.monotonic()
            step = self.to_step(a, obs)
            err = None
            try:
                await env.step(step)
                # UI-TARS convention: a trailing newline in typed text means press Enter afterward
                if a.op == "type" and a.text.endswith("\n"):
                    await env.step(pb.Action(key=pb.Key(key="Enter")))
            except grpc.aio.AioRpcError as e:
                # Record invalid action arguments (e.g., unknown key) in history for the model;
                # let Gateway handle other errors
                if e.code() != grpc.StatusCode.INVALID_ARGUMENT:
                    raise
                err = (e.details() or "")[:120]
            px = step.click if step.HasField("click") else step.scroll if step.HasField("scroll") else None
            steps.append(
                PrimitiveStep(
                    action=a.op,
                    x=px.x if px else None,
                    y=px.y if px else None,
                    text=a.text or None,
                    latency_s=time.monotonic() - start + r.latency_s,
                    ok=err is None,
                    error=err,
                )
            )
            raw = f"({a.x:g},{a.y:g})" if a.x is not None else repr(a.text)
            history.append(f"{len(history) + 1}. {a.op}{raw}" + (f" -> Failed: {err}" if err else ""))
        return ExecResult(
            status="step_limit", message=f"Not completed within {req.max_steps} steps", steps=steps, cost=cost
        )

    def to_step(self, a: VisionAction, obs: pb.Observation) -> pb.Action:
        scale = obs.screenshot_scale or 1.0
        if a.op in ("click", "scroll"):
            sx, sy = to_screenshot_px(a.x, a.y, self.coord, obs.screenshot_width, obs.screenshot_height)
            x, y = sx * scale, sy * scale
            if a.op == "click":
                return pb.Action(click=pb.Click(x=x, y=y))
            dy = {"down": SCROLL_PX, "up": -SCROLL_PX}.get(a.text, 0)
            dx = {"right": SCROLL_PX, "left": -SCROLL_PX}.get(a.text, 0)
            return pb.Action(scroll=pb.Scroll(x=x, y=y, delta_x=dx, delta_y=dy))
        if a.op == "type":
            return pb.Action(type=pb.Type(text=a.text.rstrip("\n")))
        if a.op == "key":
            return pb.Action(key=pb.Key(key=KEY_NAMES.get(a.text.lower(), a.text)))
        return pb.Action(wait=pb.Wait(ms=1000))
