"""视觉执行器：看截图输出坐标动作，经 envd 的 Step 执行，能处理 iframe、Canvas、Shadow DOM。

坐标系按模型配置（Role.coord）：
  uitars   UI-TARS：模型输入图按 smart_resize（28 的倍数）缩放后的像素
  norm1000 0–1000 归一化坐标（seed-2.0-mini、Qwen3-VL、qwen3.5-flash）
  pixel    截图像素（GLM 系列）
统一换算到截图像素后，再乘以 Observation.screenshot_scale 得到页面 CSS 像素。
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
from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard
from reflexarc.executors.dom import add_cost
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
- Use Chinese in `Thought` part.
- Write a small plan and finally summarize your next action (with its target element) in one sentence in `Thought` part.

## User Instruction
{instruction}
"""

COORD_HINT = {
    "norm1000": "x、y 是 0 到 1000 的归一化坐标，左上角为 (0, 0)，右下角为 (1000, 1000)",
    "pixel": "x、y 是截图上的像素坐标，截图宽 {w}、高 {h}",
}

GENERIC_PROMPT = """你是一个图形界面操作代理，根据屏幕截图完成子目标。每次只做一个动作。
输出格式（两行）：
Thought: 一句话说明你要操作哪个元素
Action: 下面动作之一
  click(x, y)              {coord}
  type("文字")             向当前焦点输入框输入文字（先点击输入框）
  hotkey("enter")          按键
  scroll(x, y, "down")     在 (x, y) 处滚动，方向 up / down
  finished("结论")         子目标已经完成时输出，结论写读到的信息或完成情况
子目标：{instruction}
"""

CARD = ExecutorCard(
    name="vision",
    description="看截图按坐标点击、输入、滚动；能处理 iframe、Canvas 图表和 Shadow DOM 组件，但比 jev 慢、贵",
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
    """Qwen2-VL 系列的输入图缩放规则：边长取 factor 的倍数，像素数限制在 [min_px, max_px]。"""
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
    """解析模型输出的最后一个 Action；兼容 UI-TARS 的 start_box、<point> 和普通 click(x, y) 写法。"""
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
            # 给的是框 (x1,y1,x2,y2) 时取中心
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
        # 给 Planner 的观测截图只有 768 宽；视觉模型用全分辨率截图定位更准，经 CDP 直接截取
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
                text += "\n已执行的动作：\n" + "\n".join(history)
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
                history.append(f"{len(history) + 1}. 输出无法解析")
                steps.append(PrimitiveStep(action="invalid", ok=False, error=r.text[:200], latency_s=r.latency_s))
                continue
            if a.op == "finished":
                return ExecResult(status="claimed_done", message=a.text, steps=steps, cost=cost)
            start = time.monotonic()
            step = self.to_step(a, obs)
            err = None
            try:
                await env.step(step)
                # UI-TARS 的约定：输入内容以换行结尾表示输入后回车
                if a.op == "type" and a.text.endswith("\n"):
                    await env.step(pb.Action(key=pb.Key(key="Enter")))
            except grpc.aio.AioRpcError as e:
                # 动作参数不合法（如未知按键）写进历史，交给模型下一步处理；其他错误交给 Gateway 处理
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
            history.append(f"{len(history) + 1}. {a.op}{raw}" + (f" -> 失败：{err}" if err else ""))
        return ExecResult(status="step_limit", message=f"{req.max_steps} 步内没有完成", steps=steps, cost=cost)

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
