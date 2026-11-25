"""Planner 策略：每回合根据上下文输出一个动作 JSON（原始文本）。

- RuleRouter：规则路由基线；mode="fast" / "vision" 分别是全程快执行器、全程视觉两个基线
- ScoredRouter：路由小模型基线；VerifierRouter：Verifier 固定阈值路由基线
- TeacherPolicy：用 OpenRouter 上的强模型充当 Planner（teacher 模式）
训练好的 Planner（vLLM）在 M4 接入，同样实现 Policy 协议。
"""

import json
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.gateway import Gateway
from reflexarc.planner.prompt import PlannerContext, TurnFeedback


@dataclass
class Decision:
    """一回合的决策：原始输出文本，以及这次决策的 token 和花费（规则策略为 0）。"""

    text: str
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


class Policy(Protocol):
    name: str

    async def decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> Decision: ...


def needs_vision(obs: pb.Observation) -> bool:
    f = obs.features
    return f.has_iframe or f.has_canvas or f.shadow_root_count > 0


@dataclass
class RuleRouter:
    """规则路由：整个任务作为一个子目标派出去；页面有 iframe / Canvas / Shadow DOM 时派给视觉执行器；
    执行器自报完成就 finish，失败一次后换另一个执行器重试，再失败就 abort。"""

    mode: Literal["rule", "fast", "vision"] = "rule"
    fast: str = "jev"
    vision: str = "vision"
    max_steps: int = 12

    @property
    def name(self) -> str:
        return {"rule": "rule-router", "fast": "all-fast", "vision": "all-vision"}[self.mode]

    async def decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> Decision:
        return Decision(self._decide(ctx, obs, last))

    def _decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> str:
        if last is not None and last.result is not None:
            r = last.result
            if r.status == "claimed_done":
                return dump({"action": "finish", "answer": r.message})
            tried = [m for m in ctx.messages() if m["role"] == "assistant"]
            if r.error_code or len(tried) >= 2:
                return dump(
                    {"action": "abort", "reason": f"执行器 {last.executor} 未完成：{r.status} {r.error_code or ''}"}
                )
            retry = self.vision if last.executor == self.fast and self.mode == "rule" else last.executor
            return dump(
                {"action": "dispatch", "executor": retry, "subgoal": ctx.instruction, "max_steps": self.max_steps}
            )
        if self.mode == "fast":
            executor = self.fast
        elif self.mode == "vision":
            executor = self.vision
        else:
            executor = self.vision if needs_vision(obs) else self.fast
        return dump(
            {"action": "dispatch", "executor": executor, "subgoal": ctx.instruction, "max_steps": self.max_steps}
        )


@dataclass
class ScoredRouter(RuleRouter):
    """路由小模型基线：第一次派发按“快执行器成功概率”是否达到阈值决定派给谁，之后的回退与规则路由相同。

    scores 以任务指令为键（Planner 上下文里只有指令，没有任务 id）。
    """

    scores: dict[str, float] = field(default_factory=dict)
    tau: float = 0.5

    @property
    def name(self) -> str:
        return f"score-router@{self.tau:g}"

    def _decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> str:
        if last is not None:
            return super()._decide(ctx, obs, last)
        p = self.scores.get(ctx.instruction, 0.0)
        executor = self.fast if p >= self.tau else self.vision
        return dump(
            {"action": "dispatch", "executor": executor, "subgoal": ctx.instruction, "max_steps": self.max_steps}
        )


@dataclass
class VerifierRouter(RuleRouter):
    """固定阈值路由基线（架构文档 8.4），用 Verifier 的 p_done 代替执行器自报。没有 Verifier 输出时退回到相信自报。

    - mode="fast"（架构文档的定义）：先派快执行器；p_done ≥ τ 就 finish，否则或执行器报错时切视觉，视觉也不行就 abort。
    - mode="rule"：派发和重试都与规则路由相同，只把“自报完成”换成“p_done ≥ τ”，用来单独衡量 Verifier 的作用。
    - veto=True：Verifier 只能否决执行器的“自报完成”，不能把超步数之类的结果升级成完成。
    """

    mode: Literal["rule", "fast", "vision"] = "fast"
    tau: float = 0.5
    veto: bool = False

    @property
    def name(self) -> str:
        return f"verifier-router-{self.mode}{'-veto' if self.veto else ''}@{self.tau:g}"

    def _decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> str:
        if last is None or last.result is None:
            return super()._decide(ctx, obs, last)
        r = last.result
        p = last.verifier.p_done if last.verifier is not None else float(r.status == "claimed_done")
        if self.veto and r.status != "claimed_done":
            p = 0.0
        if self.mode == "rule":
            status = "claimed_done" if not r.error_code and p >= self.tau else "verifier_rejected"
            return super()._decide(ctx, obs, replace(last, result=replace(r, status=status)))
        if not r.error_code and p >= self.tau:
            return dump({"action": "finish", "answer": r.message})
        if last.executor == self.vision:
            return dump(
                {"action": "abort", "reason": f"视觉执行器未完成：{r.status} {r.error_code or ''}，p_done={p:.2f}"}
            )
        return dump(
            {"action": "dispatch", "executor": self.vision, "subgoal": ctx.instruction, "max_steps": self.max_steps}
        )


@dataclass
class TeacherPolicy:
    """hints 以任务指令为键：采集 SFT 数据时给 teacher 的参考计划，只在调用模型时临时拼进 system prompt，
    不进 PlannerContext，所以轨迹里记录的提示文本和学生训练时看到的完全一样。"""

    gateway: Gateway
    role: str = "teacher"
    name: str = "teacher"
    temperature: float = 0.0
    hints: dict[str, str] = field(default_factory=dict)

    async def decide(self, ctx: PlannerContext, obs: pb.Observation, last: TurnFeedback | None) -> Decision:
        messages = ctx.messages()
        hint = self.hints.get(ctx.instruction)
        if hint:
            messages[0] = {"role": "system", "content": messages[0]["content"] + "\n\n" + hint}
        r = await self.gateway.chat(self.role, messages, max_tokens=300, temperature=self.temperature)
        return Decision(r.text, r.input_tokens, r.output_tokens, r.cost_usd)


def dump(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False)
