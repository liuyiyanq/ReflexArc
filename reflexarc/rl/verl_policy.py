"""verl-independent parts of RL-03: converting Planner context into verl messages, recording tokens during
generation in VerlPolicy, and slicing episodes into training samples.

The verl adapter (reflexarc/rl/verl_agent_loop.py) only wraps verl's token merging and generation APIs into
TokenBackend, allowing everything here to be unit-tested without verl installed.

Token recording matches verl's ToolAgentLoop: prompt_ids holds the full sequence, response_mask covers
everything after the initial prompt, with 1 for Planner-generated tokens and 0 for observations, executor
results, and Verifier outputs (architecture doc section 8.2).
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

# Synthetic abort emitted by Policy when generated tokens exceed response_length;
# not model-generated and excluded from the token sequence.
TRUNCATED_ACTION = json.dumps({"action": "abort", "reason": "exceeded response_length"}, ensure_ascii=False)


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
    """Planner context embeds images as data URLs; verl expects {"type": "image"} placeholders with images passed
    separately in order. Also attach the image object inside the placeholder so incremental context merges on
    later turns can retrieve it and expand the placeholder into per-patch tokens.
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
    """One instance per episode: merges new observations into the token sequence each turn, then generates."""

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
                # Do not merge this observation: truncating by length would cut off its image tokens while
                # leaving the image in self.images, causing a mismatch during training.
                self.truncated = True
                return Decision(TRUNCATED_ACTION)
            self.ids, self.mask = ids, mask
        self.images = images
        new_ids = await self.backend.generate(self.ids, self.images)
        self.ids, self.mask = await self.backend.merge_assistant(self.ids, new_ids, self.mask)
        text = self.backend.decode(new_ids)
        # Agent Loop appends the same text to the context; used next turn to detect newly added messages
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
    """Split into initial prompt and subsequent response. On environment failure (reward is None), zero out the
    mask and set reward to 0 so `grpo_drop_env` drops the episode (reflexarc/rl/advantage.py).
    If failure occurred before generating any token (e.g., Reset failure), use fallback_ids as prompt and a single
    placeholder token as response.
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
