"""RL-03 的 verl 集成测试：真实的 verl Continuous Token 拼接 + Qwen3-VL 的 tokenizer / processor，
vLLM 生成和 envd 换成假的。只在装了 rl extra 的环境里跑（CI 和 Mac 上跳过）。

  UV_PROJECT_ENVIRONMENT=/data/venv-rl uv run --extra rl pytest -q tests/test_verl_agent_loop.py
"""

import asyncio
import os
from dataclasses import dataclass, field

import pytest

pytest.importorskip("verl")
pytest.importorskip("vllm")

import test_agent_loop  # noqa: E402
from omegaconf import OmegaConf  # noqa: E402
from test_agent_loop import TASK, FakeClient, FakeExecutor, done  # noqa: E402
from test_rl_verl import DISPATCH, FINISH, png  # noqa: E402
from transformers import AutoProcessor  # noqa: E402

from reflexarc.data.writer import TrajectoryWriter  # noqa: E402
from reflexarc.env.v1 import env_pb2 as pb  # noqa: E402
from reflexarc.executors.base import ExecResult  # noqa: E402
from reflexarc.executors.gateway import Gateway, GatewayConfig  # noqa: E402
from reflexarc.rl import verl_agent_loop as val  # noqa: E402
from reflexarc.rl.reward import LatencyModel, References, RewardConfig  # noqa: E402

MODEL = os.environ.get("REFLEXARC_TEST_VL_MODEL", "Qwen/Qwen3-VL-4B-Instruct")


@dataclass
class FakeTokenOutput:
    token_ids: list[int]
    num_preempted: int = 0
    log_probs: list[float] | None = None
    extra_fields: dict = field(default_factory=dict)


class FakeServer:
    def __init__(self, tokenizer, outputs: list[str]) -> None:
        self.tokenizer = tokenizer
        self.outputs = outputs
        self.calls: list[tuple[int, int]] = []
        self.max_tokens: list[int | None] = []

    async def generate(self, request_id, *, prompt_ids, sampling_params, image_data=None, **kwargs):
        self.calls.append((len(prompt_ids), len(image_data or [])))
        self.max_tokens.append(sampling_params.get("max_tokens"))
        text = self.outputs.pop(0)
        return FakeTokenOutput(self.tokenizer.encode(text) + [self.tokenizer.convert_tokens_to_ids("<|im_end|>")])


@pytest.fixture(autouse=True)
def real_screenshots(monkeypatch) -> None:
    async def observe(self):
        return pb.Observation(url="http://app/", screenshot=png(28 * 8, 28 * 6), features=self.features)

    monkeypatch.setattr(test_agent_loop.FakeEnv, "observe", observe)


def make_agent_loop(tmp_path, outputs: list[str], fast_results: list[ExecResult]):
    processor = AutoProcessor.from_pretrained(MODEL)
    server = FakeServer(processor.tokenizer, outputs)
    config = OmegaConf.create(
        {"actor_rollout_ref": {"rollout": {"prompt_length": 8192, "response_length": 8192}}, "data": {}}
    )
    val._resources = val.Resources(
        cfg=val.RLConfig(),
        tasks={TASK.id: TASK},
        client=FakeClient(),
        gateway=Gateway(GatewayConfig(platforms={}, roles={})),
        executors={"jev": FakeExecutor("jev", fast_results), "vision": FakeExecutor("vision", [])},
        verifier=None,
        writer=TrajectoryWriter(tmp_path),
        reward_cfg=RewardConfig(),
        latency=LatencyModel(step_s={"jev": 1.0}),
        refs=References(t_ref={TASK.id: 10.0}, c_ref={TASK.id: 0.01}),
    )
    loop = val.PlannerAgentLoop(
        trainer_config=_wrap(config),
        server_manager=server,
        tokenizer=processor.tokenizer,
        processor=processor,
        dataset_cls=None,
        data_config=_wrap(config.data),
        hf_model_type="qwen3_vl",
    )
    return loop, server, processor


def _wrap(cfg):
    from verl.experimental.agent_loop.agent_loop import DictConfigWrap

    return DictConfigWrap(cfg)


def run(tmp_path, outputs, fast_results):
    """verl 在事件循环里构造 AgentLoop（基类构造时取当前循环），这里照做。"""

    async def main():
        loop, server, processor = make_agent_loop(tmp_path, outputs, fast_results)
        return await loop.run({}, extra_info={"task_id": TASK.id, "seed": 1}), server, processor

    return asyncio.run(main())


def test_planner_agent_loop_tokens(tmp_path) -> None:
    out, server, processor = run(tmp_path, [DISPATCH, FINISH], [done()])
    tok = processor.tokenizer
    assert [n for _, n in server.calls] == [1, 2], "每回合生成时带上到目前为止的全部截图"
    assert server.max_tokens == [val.TURN_MAX_TOKENS] * 2, "每回合单独限制生成长度"
    assert out.reward_score > 0.5 and out.extra_fields["success"] and not out.extra_fields["env_failure"]
    assert len(out.response_ids) == len(out.response_mask)

    planner = tok.decode([t for t, m in zip(out.response_ids, out.response_mask, strict=True) if m])
    others = tok.decode([t for t, m in zip(out.response_ids, out.response_mask, strict=True) if not m])
    assert DISPATCH in planner and FINISH in planner, "Planner 生成的 token 都在 mask 里"
    assert "上一回合" in others and "上一回合" not in planner, "观测和执行器反馈不进 mask"

    vision_start = tok.convert_tokens_to_ids("<|vision_start|>")
    full = out.prompt_ids + out.response_ids
    assert full.count(vision_start) == len(out.multi_modal_data["images"]) == 2, "图片占位与图片一一对应"
    assert out.prompt_ids.count(vision_start) == 1


def test_planner_agent_loop_env_failure(tmp_path) -> None:
    error = ExecResult(status="error", error_code="env_lost")
    out, _, _ = run(tmp_path, [DISPATCH], [error])
    assert out.extra_fields["env_failure"] and out.reward_score == 0.0
    assert set(out.response_mask) == {0}
