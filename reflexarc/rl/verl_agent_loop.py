"""RL-03: Integrate Agent Loop with verl 0.9.1's async multi-turn interface (imported only on Linux with `rl` extra).

Per episode: verl supplies task_id and seed -> run a full Agent Loop via VerlPolicy (Planner served by verl's vLLM)
-> score with RL-04's reward function and write directly to reward_score so verl does not recompute rewards.
Environment-failure episodes get an all-zero mask per `to_sample`, which `grpo_drop_env` uses to drop them.

Required launch flags:
- actor_rollout_ref.rollout.agent.agent_loop_config_path=configs/rl_agent_loop.yaml
- algorithm.adv_estimator=grpo_drop_env
- +ray_kwargs.ray_init.runtime_env.worker_process_setup_hook=reflexarc.rl.verl_agent_loop.setup
  (verl Ray workers run in separate processes and register the advantage estimator via this hook)
- Environment variable REFLEXARC_RL_CONFIG pointing to envd, Verifier, and reward-reference settings
  (default: configs/rl.yaml)
"""

import asyncio
import os
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import yaml
from dotenv import load_dotenv
from verl.experimental.agent_loop.agent_loop import AgentLoopBase, AgentLoopMetrics, AgentLoopOutput, register
from verl.trainer.ppo.core_algos import ADV_ESTIMATOR_REGISTRY, register_adv_est

from reflexarc.data.tasks import TaskSpec, load_tasks
from reflexarc.data.writer import TrajectoryWriter
from reflexarc.executors.base import Executor
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.executors.jev import JevExecutor
from reflexarc.executors.vision import VisionExecutor
from reflexarc.rl.advantage import grpo_drop_env_advantage
from reflexarc.rl.reward import LatencyModel, References, RewardConfig, load_refs, reward
from reflexarc.rl.verl_policy import VerlPolicy, to_sample
from reflexarc.rollout.env_client import EnvClient
from reflexarc.rollout.loop import AgentLoop, LoopConfig
from reflexarc.verifier.client import HttpVerifier

ADV_ESTIMATOR = "grpo_drop_env"
# Per-turn Planner generation cap, matching the teacher during SFT data collection (normal actions are <100 tokens).
# Without a cap, vLLM uses the remaining response_length and a runaway turn can emit tens of thousands of tokens,
# stalling the entire generation step.
TURN_MAX_TOKENS = 300


def setup() -> None:
    """Ray worker_process_setup_hook: register the advantage estimator idempotently."""
    if ADV_ESTIMATOR not in ADV_ESTIMATOR_REGISTRY:
        register_adv_est(ADV_ESTIMATOR)(grpo_drop_env_advantage)


setup()


@dataclass
class RLConfig:
    envd: str = "127.0.0.1:50051"
    models: str = "configs/models.yaml"
    reward_refs: str = "configs/reward_refs.json"
    # Task directory layout is <app>/tasks/*.yaml; can point to a custom task set.
    tasks_dir: str = "apps"
    # Empty disables the Verifier, so the Planner will not see p_done
    verifier_url: str = ""
    trajectories: str = "runs/rl-rollouts"
    split: str = "rl"
    # All G episodes for the same task queue on the same app pool; the 180s default timeout is too short
    # and would falsely mark queued episodes as environment failures.
    reset_timeout_s: float = 1800.0

    @classmethod
    def load(cls) -> "RLConfig":
        path = Path(os.environ.get("REFLEXARC_RL_CONFIG", "configs/rl.yaml"))
        return cls(**(yaml.safe_load(path.read_text()) or {}))


@dataclass
class Resources:
    """Per-worker singleton resources: envd client, executors, gateway, Verifier client, writer, and reward refs."""

    cfg: RLConfig
    tasks: dict[str, TaskSpec]
    client: EnvClient
    gateway: Gateway
    executors: dict[str, Executor]
    verifier: HttpVerifier | None
    writer: TrajectoryWriter
    reward_cfg: RewardConfig
    latency: LatencyModel
    refs: References


_resources: Resources | None = None
# Weight version used by the most recent generation in this process. verl requires every episode to carry
# a version when computing staleness; episodes that fail before any generation (e.g., Reset failure) borrow this.
_last_global_steps = 0
_resources_lock = asyncio.Lock()


async def get_resources() -> Resources:
    global _resources
    async with _resources_lock:
        if _resources is None:
            # verl workers run in separate processes, so load API keys from the repo root .env here
            load_dotenv(Path(".env"))
            cfg = RLConfig.load()
            gw = Gateway(GatewayConfig.load(Path(cfg.models)))
            latency, refs = load_refs(Path(cfg.reward_refs))
            _resources = Resources(
                cfg=cfg,
                tasks=load_tasks(Path(cfg.tasks_dir)),
                client=EnvClient(cfg.envd, reset_timeout=cfg.reset_timeout_s),
                gateway=gw,
                executors={"jev": JevExecutor(gw), "vision": VisionExecutor(gw)},
                verifier=HttpVerifier(cfg.verifier_url) if cfg.verifier_url else None,
                writer=TrajectoryWriter(Path(cfg.trajectories)),
                reward_cfg=RewardConfig(),
                latency=latency,
                refs=refs,
            )
    return _resources


class VerlBackend:
    """Wrap verl's Continuous Token merging and vLLM generation APIs as the TokenBackend expected by VerlPolicy."""

    def __init__(self, loop: AgentLoopBase, sampling_params: dict, metrics: dict) -> None:
        self.loop = loop
        self.sampling_params = sampling_params
        self.metrics = metrics
        self.request_id = uuid4().hex
        self.global_steps: list[int] = []

    async def build_initial(self, messages, images):
        return await self.loop.ct_build_initial_tokens(messages, images=images or None)

    async def merge_context(self, previous, messages, ids, mask):
        merged, mask, _ = await self.loop.ct_merge_context_msg(previous, messages, ids, mask)
        return merged.token_ids, mask

    async def merge_assistant(self, ids, new_ids, mask):
        merged, mask, _ = await self.loop.ct_merge_assistant_token(ids, new_ids, mask)
        return merged.token_ids, mask

    async def generate(self, ids, images):
        out = await self.loop.server_manager.generate(
            request_id=self.request_id,
            prompt_ids=ids,
            sampling_params={**self.sampling_params, "max_tokens": TURN_MAX_TOKENS},
            image_data=images or None,
        )
        self.metrics["num_preempted"] = self.metrics.get("num_preempted", 0) + max(0, out.num_preempted or 0)
        steps = out.extra_fields.get("global_steps")
        if steps is not None:
            global _last_global_steps
            _last_global_steps = int(steps)
            self.global_steps.append(_last_global_steps)
        return out.token_ids

    def decode(self, ids):
        return self.loop.tokenizer.decode(ids, skip_special_tokens=True)


@register("reflexarc_planner")
class PlannerAgentLoop(AgentLoopBase):
    async def run(self, sampling_params: dict, **kwargs) -> AgentLoopOutput:
        res = await get_resources()
        info = kwargs["extra_info"]
        task = res.tasks[info["task_id"]]
        response_length = self.rollout_config.response_length
        metrics: dict = {}
        backend = VerlBackend(self, sampling_params, metrics)
        policy = VerlPolicy(backend, response_length=response_length)
        loop = AgentLoop(
            res.client,
            policy,
            res.executors,
            res.gateway,
            res.writer,
            verifier=res.verifier,
            cfg=LoopConfig(split=res.cfg.split),
        )
        ep = await loop.run(task, int(info["seed"]))
        score = reward(ep, res.reward_cfg, res.latency, res.refs)
        sample = to_sample(policy, score, response_length, fallback_ids=self.tokenizer.encode(task.instruction))
        return AgentLoopOutput(
            prompt_ids=sample.prompt_ids,
            response_ids=sample.response_ids,
            response_mask=sample.response_mask,
            multi_modal_data={"images": policy.images} if policy.images else {},
            reward_score=sample.reward,
            num_turns=len(ep.turns) * 2 + 1,
            metrics=AgentLoopMetrics(num_preempted=metrics.get("num_preempted", -1)),
            extra_fields={
                "min_global_steps": min(backend.global_steps, default=_last_global_steps),
                "max_global_steps": max(backend.global_steps, default=_last_global_steps),
                "episode_id": ep.episode_id,
                "success": ep.success,
                "env_failure": sample.env_failure,
                "truncated": policy.truncated,
            },
        )
