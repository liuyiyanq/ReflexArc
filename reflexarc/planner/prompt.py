"""Planner 的输入构造：system prompt、只追加不改写的历史、观测拼装。

每一回合的消息列表都是上一回合的前缀，vLLM 的 Prefix Caching 才能命中；同一任务的 G 条 rollout 的
system prompt 和首条用户消息完全相同。
"""

import base64
from dataclasses import dataclass, field
from typing import Any

from reflexarc.data.schema import VerifierOutput
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult, ExecutorCard

# 单条轨迹的上下文上限（token，粗估）；超过后截断轨迹，按 S = 0 处理
MAX_CONTEXT_TOKENS = 16_000
# 768 宽截图在 Qwen3-VL 里约 360 个视觉 token
IMAGE_TOKENS = 360
MESSAGE_SUMMARY_CHARS = 200
# 每次观测里无障碍树的 token 上限：历史只追加不改写，旧观测无法事后压缩，只能在写入时就控制长度。
# 门槛实验里 teacher 的观测中位数约 390、P90 约 960 token，按 600 截断后 14k 预算能放下 12 回合以上
AX_MAX_TOKENS = 600

SYSTEM_TEMPLATE = """你是网页自动化任务的规划器。你不直接操作页面，\
而是把任务拆成子目标，交给合适的执行器去做，并根据结果决定下一步。

可用的执行器：
{cards}

每一回合只输出一个 JSON 对象，不要输出其他内容：
{{"action": "dispatch", "executor": "执行器名", "subgoal": "一个页面上的一件具体的事", "max_steps": 10}}
{{"action": "finish", "answer": "信息检索类任务填答案，其他任务留空"}}
{{"action": "abort", "reason": "无法完成的原因"}}

规则：
- 一个子目标对应一个页面上的一件事，比如“在某页查出某个值”或“在某页填完并提交某个表单”，一般给 8–12 步；\
不要把“点一个链接”这样的单步操作单独派出去。
- 子目标要写清楚去哪个页面、做什么；填表时按表单顺序写出每个字段和值；查值时要求“只回答值本身”。
- 前面查到的值，直接写进后面的子目标里。
- 执行器自报的结果不一定可信，以页面观测和完成度估计为准；核对不了时，可以派执行器去页面上查看确认。
- 子目标没有完成时，可以换个写法重试，或交给其他执行器。
- 页面含 iframe、Canvas 或 Shadow DOM 时，DOM 类执行器可能看不到目标元素，考虑交给视觉执行器。
- 确认任务已经完成后再输出 finish。"""


class ContextLimitError(RuntimeError):
    """轨迹上下文超过上限。"""


@dataclass
class TurnFeedback:
    """上一回合的结果：执行器结果、Verifier 输出，或动作解析错误。"""

    executor: str | None = None
    subgoal: str | None = None
    result: ExecResult | None = None
    verifier: VerifierOutput | None = None
    parse_error: str | None = None


@dataclass
class PlannerContext:
    cards: list[ExecutorCard]
    instruction: str
    max_tokens: int = MAX_CONTEXT_TOKENS
    _messages: list[dict[str, Any]] = field(default_factory=list)
    _tokens: int = 0

    def __post_init__(self) -> None:
        system = SYSTEM_TEMPLATE.format(cards="\n".join(c.render() for c in self.cards))
        self._append({"role": "system", "content": system})

    @property
    def executors(self) -> set[str]:
        return {c.name for c in self.cards}

    @property
    def tokens(self) -> int:
        return self._tokens

    def messages(self) -> list[dict[str, Any]]:
        """返回当前消息列表的浅拷贝；调用方不应修改其中的消息。"""
        return list(self._messages)

    def add_observation(self, obs: pb.Observation, feedback: TurnFeedback | None = None) -> None:
        """追加一条用户消息：首回合带任务指令，之后带上一回合的反馈。"""
        parts: list[str] = []
        if len(self._messages) == 1:
            parts.append(f"任务：{self.instruction}")
        if feedback is not None:
            parts.append(render_feedback(feedback))
        parts.append(render_observation(obs))
        content: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(parts)}]
        if obs.screenshot:
            url = "data:image/png;base64," + base64.b64encode(obs.screenshot).decode()
            content.append({"type": "image_url", "image_url": {"url": url}})
        self._append({"role": "user", "content": content})

    def add_action(self, raw_output: str) -> None:
        """追加 Planner 的原始输出（不合法的输出也原样保留，保证前缀不变）。"""
        self._append({"role": "assistant", "content": raw_output})

    def _append(self, msg: dict[str, Any]) -> None:
        cost = message_tokens(msg)
        if self._tokens + cost > self.max_tokens:
            raise ContextLimitError(f"context {self._tokens + cost} tokens exceeds {self.max_tokens}")
        self._messages.append(msg)
        self._tokens += cost


def render_observation(obs: pb.Observation) -> str:
    f = obs.features
    feats = [
        f"iframe={'有' if f.has_iframe else '无'}",
        f"canvas={'有' if f.has_canvas else '无'}",
        f"shadow_root={f.shadow_root_count}",
        f"可交互元素={f.interactive_count}",
    ]
    return (
        f"当前页面：{obs.title}\nURL：{obs.url}\n页面特征：{'，'.join(feats)}\n"
        f"无障碍树：\n{clip_lines(obs.ax_tree.rstrip(), AX_MAX_TOKENS) or '（空）'}"
    )


def clip_lines(text: str, max_tokens: int) -> str:
    """按行截断到 max_tokens 以内，截掉的部分用一行说明代替。"""
    if text_tokens(text) <= max_tokens:
        return text
    out, used = [], 0
    lines = text.split("\n")
    for line in lines:
        cost = text_tokens(line) + 1
        if used + cost > max_tokens:
            break
        out.append(line)
        used += cost
    return "\n".join(out) + f"\n…（后面还有 {len(lines) - len(out)} 行，已省略）"


def render_feedback(fb: TurnFeedback) -> str:
    if fb.parse_error is not None:
        return f"上一回合的输出不合法，已按无操作处理：{fb.parse_error}"
    lines = []
    if fb.result is not None:
        r = fb.result
        msg = r.message if len(r.message) <= MESSAGE_SUMMARY_CHARS else r.message[:MESSAGE_SUMMARY_CHARS] + "…"
        line = f"上一回合：{fb.executor} 执行「{fb.subgoal}」，状态 {r.status}，{len(r.steps)} 步，{r.latency_s:.1f}s"
        if r.error_code:
            line += f"，错误 {r.error_code}"
        lines.append(line)
        if msg:
            lines.append(f"执行器自述：{msg}")
    if fb.verifier is not None:
        v = fb.verifier
        ms = "，".join(f"{k}={p:.2f}" for k, p in sorted(v.milestone_probs.items()))
        lines.append(f"子目标完成度估计：{v.p_done:.2f}" + (f"；里程碑：{ms}" if ms else ""))
    return "\n".join(lines)


def message_tokens(msg: dict[str, Any]) -> int:
    """粗估消息的 token 数：ASCII 约 4 字符一个 token，其他字符一个字一个 token，图片按固定值。"""
    content = msg["content"]
    parts = [content] if isinstance(content, str) else content
    total = 4
    for p in parts:
        if isinstance(p, str):
            total += text_tokens(p)
        elif p.get("type") == "text":
            total += text_tokens(p["text"])
        else:
            total += IMAGE_TOKENS
    return total


def text_tokens(s: str) -> int:
    ascii_chars = sum(1 for c in s if ord(c) < 128)
    return ascii_chars // 4 + (len(s) - ascii_chars)
