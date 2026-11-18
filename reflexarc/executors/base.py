"""执行器统一接口：Planner 按名字选执行器，执行器按子目标操作页面并返回结果。"""

from dataclasses import dataclass, field
from typing import Protocol

from reflexarc.data.schema import Cost, ExecStatus, PrimitiveStep
from reflexarc.rollout.env_client import EnvHandle


@dataclass(frozen=True)
class ExecutorCard:
    """执行器能力说明，会渲染进 Planner 的 system prompt。"""

    name: str
    description: str
    # 不擅长的页面特征，如 has_iframe、has_canvas、shadow_root
    weak_on: tuple[str, ...] = ()
    est_step_latency_s: float = 1.0
    est_step_cost_usd: float = 0.0

    def render(self) -> str:
        weak = f"；不擅长：{'、'.join(self.weak_on)}" if self.weak_on else ""
        return (
            f"- {self.name}：{self.description}（单步约 {self.est_step_latency_s:g}s、"
            f"${self.est_step_cost_usd:.4f}{weak}）"
        )


@dataclass
class ExecRequest:
    subgoal: str
    max_steps: int
    deadline_s: float


@dataclass
class ExecResult:
    status: ExecStatus
    # 执行器自己的结论，不可直接信任
    message: str = ""
    steps: list[PrimitiveStep] = field(default_factory=list)
    latency_s: float = 0.0
    cost: Cost = field(default_factory=Cost)
    # 非空表示基础设施异常（上游不可用、超预算、环境失效），与执行失败区分开
    error_code: str | None = None


class Executor(Protocol):
    name: str
    card: ExecutorCard

    async def run(self, req: ExecRequest, env: EnvHandle) -> ExecResult: ...


def add_cost(a: Cost, b: Cost) -> Cost:
    return Cost(
        api_usd=a.api_usd + b.api_usd,
        input_tokens=a.input_tokens + b.input_tokens,
        output_tokens=a.output_tokens + b.output_tokens,
        gpu_s=a.gpu_s + b.gpu_s,
    )
