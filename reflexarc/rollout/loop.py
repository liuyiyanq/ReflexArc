"""Agent Loop: full lifecycle of a single trajectory (Architecture Doc Section 3).

Reset -> Observe -> [Planner decision -> dispatch to executor -> Observe -> Verifier] x N -> Verify -> Release
Final success is determined by envd's Verify; Verifier output is returned to the Planner and used by threshold routing.
"""

import logging
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from typing import Protocol

from reflexarc import obs
from reflexarc.data.schema import Cost, Episode, ExecutorCall, Failure, PlannerTurn, VerifierOutput
from reflexarc.data.tasks import TaskSpec
from reflexarc.data.writer import TrajectoryWriter
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecRequest, ExecResult, Executor
from reflexarc.executors.gateway import Gateway
from reflexarc.planner.actions import Abort, ActionParseError, Dispatch, Finish, parse_action
from reflexarc.planner.prompt import ContextLimitError, PlannerContext, TurnFeedback
from reflexarc.rollout.env_client import EnvClient, EnvHandle
from reflexarc.rollout.policy import Policy

log = logging.getLogger(__name__)

# Wall-clock deadline for a single subgoal dispatch
DISPATCH_DEADLINE_S = 180.0
# These error_codes represent infrastructure failures; excluded from training and tracked in env stability metrics
ENV_ERROR_CODES = {"env_lost", "upstream_unavailable", "budget_exceeded"}


class Verifier(Protocol):
    async def score(
        self, instruction: str, subgoal: str, before: pb.Observation, after: pb.Observation, result: ExecResult
    ) -> VerifierOutput: ...


@dataclass
class LoopConfig:
    split: str = "dev"
    env_version: str = "tpl_shop_v1"
    code_commit: str = field(default_factory=lambda: git_commit())


class AgentLoop:
    def __init__(
        self,
        client: EnvClient,
        policy: Policy,
        executors: dict[str, Executor],
        gateway: Gateway,
        writer: TrajectoryWriter,
        verifier: Verifier | None = None,
        cfg: LoopConfig | None = None,
    ) -> None:
        self.client = client
        self.policy = policy
        self.executors = executors
        self.gateway = gateway
        self.writer = writer
        self.verifier = verifier
        self.cfg = cfg or LoopConfig()

    async def run(self, task: TaskSpec, seed: int) -> Episode:
        ep = Episode(
            episode_id=uuid.uuid4().hex,
            task_id=task.id,
            seed=seed,
            split=self.cfg.split,
            env_version=task.fixture,
            code_commit=self.cfg.code_commit,
            model_ckpt=self.policy.name,
            success=False,
        )
        obs.episode_id.set(ep.episode_id)
        start = time.monotonic()
        reset_s = None
        try:
            async with self.client.env(task.id, seed=seed) as env:
                # Environment readiness latency: from Reset request until the instance is ready
                reset_s = round(time.monotonic() - start, 3)
                answer = await self._turns(task, env, ep)
                v = await env.verify(answer=answer)
                ep.success = v.success
                ep.verify_details = [
                    {"index": c.index, "type": c.type, "passed": c.passed, "detail": c.detail} for c in v.checks
                ]
        except Exception as e:  # noqa: BLE001 Record env-layer exceptions as env failures without affecting other episodes
            log.warning("episode %s %s failed: %s", ep.episode_id, task.id, e)
            ep.failure = ep.failure or Failure(category="env", reason=f"{type(e).__name__}: {str(e)[:200]}")
        ep.reward = {"outcome": 1.0 if ep.success else 0.0, "wall_s": round(time.monotonic() - start, 2)}
        if reset_s is not None:
            ep.reward["reset_s"] = reset_s
        self.writer.write(ep)
        obs.EPISODES.labels(
            self.policy.name, "success" if ep.success else (ep.failure.category if ep.failure else "fail")
        ).inc()
        return ep

    async def _turns(self, task: TaskSpec, env: EnvHandle, ep: Episode) -> str:
        cards = [e.card for e in self.executors.values()]
        ctx = PlannerContext(cards=cards, instruction=task.instruction)
        obs = await env.observe()
        feedback: TurnFeedback | None = None
        for turn in range(task.max_turns):
            try:
                ctx.add_observation(obs, feedback)
            except ContextLimitError as e:
                ep.failure = Failure(category="plan", reason=f"context limit exceeded: {e}", turn_index=turn)
                return ""
            prompt_text = ctx.messages()[-1]["content"][0]["text"]
            ref = self.writer.put_screenshot(obs.screenshot) if obs.screenshot else ""
            decision = await self.policy.decide(ctx, obs, feedback)
            ctx.add_action(decision.text)
            record = PlannerTurn(
                prompt_text=prompt_text,
                features=features_of(obs),
                milestones_before=milestones_of(obs),
                observation_ref=ref,
                prompt_tokens=decision.prompt_tokens,
                completion_tokens=decision.completion_tokens,
                cost_usd=decision.cost_usd,
            )
            ep.turns.append(record)
            try:
                action = parse_action(decision.text, set(self.executors))
            except ActionParseError as e:
                record.raw_action = decision.text
                feedback = TurnFeedback(parse_error=str(e))
                continue
            record.action = action_dict(action)
            if isinstance(action, Finish):
                return action.answer
            if isinstance(action, Abort):
                ep.failure = Failure(category="plan", reason=f"abort: {action.reason}", turn_index=turn)
                return ""
            before = obs
            result = await self.gateway.run(
                self.executors[action.executor],
                ExecRequest(subgoal=action.subgoal, max_steps=action.max_steps, deadline_s=DISPATCH_DEADLINE_S),
                env,
            )
            record.exec_call = ExecutorCall(
                executor=action.executor,
                subgoal=action.subgoal,
                status=result.status,
                message=result.message,
                error_code=result.error_code,
                latency_s=result.latency_s,
                est_latency_s=self.executors[action.executor].card.est_step_latency_s * action.max_steps,
                cost=result.cost,
                steps=result.steps,
            )
            if result.error_code in ENV_ERROR_CODES:
                ep.failure = Failure(category="env", reason=result.error_code, turn_index=turn)
                return ""
            obs = await env.observe()
            record.milestones_after = milestones_of(obs)
            verifier_out = None
            if self.verifier is not None:
                verifier_out = await self.verifier.score(task.instruction, action.subgoal, before, obs, result)
                record.verifier = verifier_out
            feedback = TurnFeedback(
                executor=action.executor, subgoal=action.subgoal, result=result, verifier=verifier_out
            )
        ep.failure = ep.failure or Failure(category="plan", reason="max turns reached", turn_index=task.max_turns - 1)
        return ""


def features_of(obs: pb.Observation) -> dict:
    f = obs.features
    return {
        "has_iframe": f.has_iframe,
        "has_canvas": f.has_canvas,
        "shadow_root_count": f.shadow_root_count,
        "interactive_count": f.interactive_count,
    }


def milestones_of(obs: pb.Observation) -> dict[str, bool]:
    return {m.id: m.reached for m in obs.milestones}


def action_dict(a: Dispatch | Finish | Abort) -> dict:
    if isinstance(a, Dispatch):
        return {"action": "dispatch", "executor": a.executor, "subgoal": a.subgoal, "max_steps": a.max_steps}
    if isinstance(a, Finish):
        return {"action": "finish", "answer": a.answer}
    return {"action": "abort", "reason": a.reason}


def episode_cost(ep: Episode) -> Cost:
    """Total trajectory cost: executor calls plus Planner's own API spend."""
    total = Cost(api_usd=sum(t.cost_usd for t in ep.turns))
    for t in ep.turns:
        if t.exec_call is not None:
            c = t.exec_call.cost
            total = Cost(
                api_usd=total.api_usd + c.api_usd,
                input_tokens=total.input_tokens + c.input_tokens,
                output_tokens=total.output_tokens + c.output_tokens,
                gpu_s=total.gpu_s + c.gpu_s,
            )
    return total


def git_commit() -> str:
    try:
        return subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
