"""RL-03 中不依赖 verl 的部分：Planner 上下文转成 verl 的消息格式、边生成边记录 token 的 Policy、轨迹拆成训练样本。

verl 适配层（reflexarc/rl/verl_agent_loop.py）只负责把 verl 的 token 拼接和生成接口包成 TokenBackend。
这里可以在没有 verl 的环境里单测。

token 记录方式与 verl 的 ToolAgentLoop 相同：prompt_ids 是整条序列，response_mask 覆盖首轮 prompt 之后的部分，
Planner 生成的 token 为 1，观测、执行器结果、Verifier 输出为 0（架构文档 8.2）。
"""

import base64
import io
import json
from dataclasses import dataclass, field
from typing import Any, Protocol

from PIL import Image

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.planner.prompt import PlannerContext, TurnFeedback
from reflexarc.rollout.policy import Decision

# 生成的 token 超出 response_length 时由 Policy 代为结束；这条输出不是模型生成的，不进入 token 序列
TRUNCATED_ACTION = json.dumps({"action": "abort", "reason": "超出 response_length"}, ensure_ascii=False)


class TokenBackend(Protocol):
    async def build_initial(self, messages: list[dict], images: list[Image.Image]) -> list[int]: ...

    async def merge_context(
        self, previous: list[dict], messages: list[dict], ids: list[int], mask: list[int]
    ) -> tuple[list[int], list[int]]: ...

    async def merge_assistant(
        self, ids: list[int], new_ids: list[int], mask: list[int]
    ) -> tuple[list[int], list[int]]: ...

    async def generate(self, ids: list[int], images: list[Image.Image]) -> list[int]: ...

    def decode(self, ids: list[int]) -> str: ...


def to_verl_messages(messages: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[Image.Image]]:
    """Planner 上下文里的图片是 data URL；verl 要求消息里放 {"type": "image"} 占位，图片按出现顺序单独传。
    占位块里同时带上图片对象：后续回合的增量拼接只从消息里取图，取不到就不会把占位展开成逐 patch 的 token。
    """
    out, images = [], []
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue
        parts = []
        for p in content:
            if p["type"] == "image_url":
                data = p["image_url"]["url"].split(",", 1)[1]
                img = Image.open(io.BytesIO(base64.b64decode(data))).convert("RGB")
                images.append(img)
                parts.append({"type": "image", "image": img})
            else:
                parts.append(p)
        out.append({"role": m["role"], "content": parts})
    return out, images


@dataclass
class VerlPolicy:
    """每条轨迹一个实例：每回合把新增的观测并进 token 序列，再让 Planner 生成。"""

    backend: TokenBackend
    response_length: int
    name: str = "planner-rl"
    ids: list[int] = field(default_factory=list)
    mask: list[int] = field(default_factory=list)
    images: list[Image.Image] = field(default_factory=list)
    truncated: bool = False
    _seen: list[dict[str, Any]] = field(default_factory=list)

    async def decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> Decision:
        messages, images = to_verl_messages(ctx.messages())
        if not self.ids:
            self.ids = await self.backend.build_initial(messages, images)
        else:
            ids, mask = await self.backend.merge_context(self._seen, messages, self.ids, self.mask)
            if len(mask) >= self.response_length:
                # 不并入这次的观测：按长度截断时会切掉其中的截图 token，图片却还留在 images 里，训练时两边对不上
                self.truncated = True
                return Decision(TRUNCATED_ACTION)
            self.ids, self.mask = ids, mask
        self.images = images
        new_ids = await self.backend.generate(self.ids, self.images)
        self.ids, self.mask = await self.backend.merge_assistant(self.ids, new_ids, self.mask)
        text = self.backend.decode(new_ids)
        # Agent Loop 会把同样的文本追加进上下文，下一回合据此判断哪些消息是新增的
        self._seen = [*messages, {"role": "assistant", "content": text}]
        return Decision(text, prompt_tokens=len(self.ids) - len(new_ids), completion_tokens=len(new_ids))


@dataclass
class Sample:
    prompt_ids: list[int]
    response_ids: list[int]
    response_mask: list[int]
    reward: float
    env_failure: bool


def to_sample(policy: VerlPolicy, reward: float | None, response_length: int, fallback_ids: list[int]) -> Sample:
    """拆成首轮 prompt 和其后的 response。环境异常（reward 为 None）的轨迹 mask 全置 0、奖励记 0，
    由优势估计器 grpo_drop_env 识别后剔除（reflexarc/rl/advantage.py）。
    一个 token 都没生成就失败的（比如 Reset 失败），用 fallback_ids 充当 prompt，response 只放一个占位 token。
    """
    env_failure = reward is None
    if not policy.mask:
        ids = policy.ids or fallback_ids
        return Sample(ids, ids[-1:], [0], 0.0 if env_failure else reward, env_failure)
    n = len(policy.mask)
    response, mask = policy.ids[-n:][:response_length], policy.mask[:response_length]
    if env_failure:
        mask = [0] * len(mask)
    return Sample(policy.ids[:-n], response, mask, 0.0 if env_failure else reward, env_failure)
