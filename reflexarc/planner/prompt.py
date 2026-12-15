"""Planner input construction: system prompt, append-only history, and observation assembly.

Each turn's message list is a prefix of the next turn's so vLLM Prefix Caching can hit;
all G rollouts of the same task share the exact same system prompt and first user message.
"""

import base64
from dataclasses import dataclass, field
from typing import Any

from reflexarc.data.schema import VerifierOutput
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult, ExecutorCard

# Context limit per trajectory (rough token estimate); trajectories exceeding this are truncated and scored S = 0
MAX_CONTEXT_TOKENS = 16_000
# A 768px-wide screenshot uses roughly 360 vision tokens in Qwen3-VL
IMAGE_TOKENS = 360
MESSAGE_SUMMARY_CHARS = 200
# Token cap for the accessibility tree per observation: history is append-only and never rewritten,
# so old observations cannot be compressed later and must be bounded at write time.
# In gate experiments, teacher observations had median ~390 and P90 ~960 tokens;
# capping at 600 fits 12+ turns within a 14k budget.
AX_MAX_TOKENS = 600

SYSTEM_TEMPLATE = """You are a planner for web automation tasks. You do not interact with the page directly; \
instead, you break the task into subgoals, delegate them to suitable executors, \
and decide the next step based on the results.

Available executors:
{cards}

Output only a single JSON object per turn, with no extra text:
{{"action": "dispatch", "executor": "executor_name", "subgoal": "one specific task on a page", "max_steps": 10}}
{{"action": "finish", "answer": "answer for information-retrieval tasks; leave empty otherwise"}}
{{"action": "abort", "reason": "reason the task cannot be completed"}}

Rules:
- Each subgoal should correspond to one concrete task on a page, such as "look up a value on page X" or \
"fill out and submit a form on page X", typically given 8-12 steps; \
do not dispatch single-step actions like "click a link" on their own.
- Clearly specify which page to go to and what to do; list form fields and values in form order; \
when looking up a value, ask to "return only the value itself".
- Pass values retrieved in earlier turns directly into subsequent subgoals.
- Executor self-reports may be unreliable; rely on page observations and completion estimates, \
and dispatch an executor to inspect the page if you cannot verify.
- If a subgoal is not completed, rephrase it and retry, or delegate it to another executor.
- When a page contains iframes, Canvas, or Shadow DOM, DOM-based executors may not see the target elements; \
consider delegating to the vision executor.
- Output finish only after confirming the task is complete."""


class ContextLimitError(RuntimeError):
    """Trajectory context exceeded the token limit."""


@dataclass
class TurnFeedback:
    """Outcome of the previous turn: executor result, Verifier output, or action parse error."""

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
        """Return a shallow copy of the current message list; callers must not mutate its messages."""
        return list(self._messages)

    def add_observation(self, obs: pb.Observation, feedback: TurnFeedback | None = None) -> None:
        """Append a user message: task instruction on the first turn, previous-turn feedback thereafter."""
        parts: list[str] = []
        if len(self._messages) == 1:
            parts.append(f"Task: {self.instruction}")
        if feedback is not None:
            parts.append(render_feedback(feedback))
        parts.append(render_observation(obs))
        content: list[dict[str, Any]] = [{"type": "text", "text": "\n\n".join(parts)}]
        if obs.screenshot:
            url = "data:image/png;base64," + base64.b64encode(obs.screenshot).decode()
            content.append({"type": "image_url", "image_url": {"url": url}})
        self._append({"role": "user", "content": content})

    def add_action(self, raw_output: str) -> None:
        """Append the Planner's raw output (invalid outputs are also kept verbatim to preserve the prefix)."""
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
        f"iframe={'yes' if f.has_iframe else 'no'}",
        f"canvas={'yes' if f.has_canvas else 'no'}",
        f"shadow_root={f.shadow_root_count}",
        f"interactive_elements={f.interactive_count}",
    ]
    return (
        f"Current page: {obs.title}\nURL: {obs.url}\nPage features: {', '.join(feats)}\n"
        f"Accessibility tree:\n{clip_lines(obs.ax_tree.rstrip(), AX_MAX_TOKENS) or '(empty)'}"
    )


def clip_lines(text: str, max_tokens: int) -> str:
    """Truncate by line to fit within max_tokens, replacing omitted lines with a summary line."""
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
    return "\n".join(out) + f"\n... ({len(lines) - len(out)} more lines omitted)"


def render_feedback(fb: TurnFeedback) -> str:
    if fb.parse_error is not None:
        return f"Previous turn output was invalid and treated as a no-op: {fb.parse_error}"
    lines = []
    if fb.result is not None:
        r = fb.result
        msg = r.message if len(r.message) <= MESSAGE_SUMMARY_CHARS else r.message[:MESSAGE_SUMMARY_CHARS] + "..."
        line = (
            f'Previous turn: {fb.executor} ran "{fb.subgoal}", status {r.status}, '
            f"{len(r.steps)} steps, {r.latency_s:.1f}s"
        )
        if r.error_code:
            line += f", error {r.error_code}"
        lines.append(line)
        if msg:
            lines.append(f"Executor report: {msg}")
    if fb.verifier is not None:
        v = fb.verifier
        ms = ", ".join(f"{k}={p:.2f}" for k, p in sorted(v.milestone_probs.items()))
        lines.append(f"Subgoal completion estimate: {v.p_done:.2f}" + (f"; milestones: {ms}" if ms else ""))
    return "\n".join(lines)


def message_tokens(msg: dict[str, Any]) -> int:
    """Rough token estimate: ~4 ASCII chars per token, 1 token per non-ASCII char, fixed cost for images."""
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
