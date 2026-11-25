"""RL-03：把 Agent Loop 接进 verl 0.9.1 的异步多轮接口（只在装了 rl extra 的 Linux 环境里导入）。

每条轨迹：verl 给出任务 id 和 seed → 用 VerlPolicy（Planner 走 verl 的 vLLM 服务）跑一遍完整的 Agent Loop
→ 按 RL-04 的奖励函数打分，直接写进 reward_score，verl 不再另算奖励。环境异常的轨迹按 to_sample 的约定把 mask 置 0，
优势估计器 grpo_drop_env 据此剔除。

启动时需要：
- actor_rollout_ref.rollout.agent.agent_loop_config_path=configs/rl_agent_loop.yaml
- algorithm.adv_estimator=grpo_drop_env
- +ray_kwargs.ray_init.runtime_env.worker_process_setup_hook=reflexarc.rl.verl_agent_loop.setup
  （verl 的 Ray worker 是独立进程，靠这个钩子在每个进程里注册优势估计器）
- 环境变量 REFLEXARC_RL_CONFIG 指向 envd、Verifier、奖励参考值等配置（默认 configs/rl.yaml）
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
# 每回合 Planner 的生成上限，和采 SFT 数据时 teacher 的一致（正常动作不到 100 token）。
# 不设时 vLLM 用剩余的 response_length，偶尔一条失控的回合会连续生成上万 token，拖住整步生成。
TURN_MAX_TOKENS = 300


def setup() -> None:
    """Ray worker_process_setup_hook：注册优势估计器。重复导入时不重复注册。"""
    if ADV_ESTIMATOR not in ADV_ESTIMATOR_REGISTRY:
        register_adv_est(ADV_ESTIMATOR)(grpo_drop_env_advantage)


setup()


@dataclass
class RLConfig:
    envd: str = "127.0.0.1:50051"
    models: str = "configs/models.yaml"
    reward_refs: str = "configs/reward_refs.json"
    # 任务定义的根目录（下面是 <app>/tasks/*.yaml）；交接型任务集在 experiments/handoff-data/apps
    tasks_dir: str = "apps"
    # 为空则不接 Verifier，Planner 看不到 p_done
    verifier_url: str = ""
    trajectories: str = "runs/rl-rollouts"
    split: str = "rl"
    # 同一任务的 G 条轨迹挤在同一个应用池里排队，180 秒的默认超时不够，超时会被当成环境异常剔除
    reset_timeout_s: float = 1800.0

    @classmethod
    def load(cls) -> "RLConfig":
        path = Path(os.environ.get("REFLEXARC_RL_CONFIG", "configs/rl.yaml"))
        return cls(**(yaml.safe_load(path.read_text()) or {}))


@dataclass
class Resources:
    """每个 worker 进程一份：envd 连接、执行器、网关、Verifier 客户端、轨迹写入器和奖励参考值。"""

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
# 本进程最近一次生成用的权重版本。verl 统计轨迹陈旧度时要求每条都有版本号，
# 一次都没生成就失败的轨迹（如 Reset 失败）借用它
_last_global_steps = 0
_resources_lock = asyncio.Lock()


async def get_resources() -> Resources:
    global _resources
    async with _resources_lock:
        if _resources is None:
            # verl 的 worker 是独立进程，API key 要在这里从仓库根目录的 .env 读进来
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
    """把 verl 的 Continuous Token 拼接和 vLLM 生成接口包成 VerlPolicy 需要的 TokenBackend。"""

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
