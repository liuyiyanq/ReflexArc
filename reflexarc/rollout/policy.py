"""Planner policies: output one action JSON (raw text) per turn given the context.

- RuleRouter: rule-based routing baseline; mode="fast" / "vision" are the all-fast and all-vision baselines
- ScoredRouter: lightweight router model baseline; VerifierRouter: fixed-threshold Verifier routing baseline
- TeacherPolicy: uses a strong model on OpenRouter as the Planner (teacher mode)
The trained Planner (vLLM) plugs in at M4 and implements the same Policy protocol.
"""

import json
from dataclasses import dataclass, field, replace
from typing import Literal, Protocol

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.gateway import Gateway
from reflexarc.planner.prompt import PlannerContext, TurnFeedback


@dataclass
class Decision:
    """A single turn's decision: raw output text plus token usage and cost (0 for rule-based policies)."""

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
    """Rule-based router: dispatches the whole task as one subgoal; routes to vision on iframe / Canvas / Shadow DOM;
    finishes if the executor reports done, retries once with the other executor on failure, then aborts."""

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
                    {
                        "action": "abort",
                        "reason": f"executor {last.executor} did not complete: {r.status} {r.error_code or ''}",
                    }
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
    """Lightweight router baseline: dispatches turn 1 based on whether fast-executor success prob meets tau;
    fallback matches RuleRouter.

    scores is keyed by task instruction (PlannerContext only carries the instruction, not task_id).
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
    """Fixed-threshold routing baseline (Architecture Doc 8.4): replaces executor self-reports with Verifier p_done.
    Falls back to self-reports if no Verifier output is present.

    - mode="fast" (per Architecture Doc): try the fast executor first; finish if p_done >= tau, otherwise (or on error)
      switch to vision, and abort if vision also fails.
    - mode="rule": same dispatch and retry logic as RuleRouter, replacing "claimed_done" with "p_done >= tau"
      to isolate the Verifier's effect.
    - veto=True: Verifier can only veto "claimed_done", never promote step_limit or similar outcomes to done.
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
                {
                    "action": "abort",
                    "reason": f"vision executor did not complete: {r.status} {r.error_code or ''}, p_done={p:.2f}",
                }
            )
        return dump(
            {"action": "dispatch", "executor": self.vision, "subgoal": ctx.instruction, "max_steps": self.max_steps}
        )


@dataclass
class TeacherPolicy:
    """hints is keyed by task instruction: reference plans for SFT data collection are appended temporarily
    to the system prompt only at model-call time, never stored in PlannerContext,
    so recorded prompt text matches exactly what the student sees during training."""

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
