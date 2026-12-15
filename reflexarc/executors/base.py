"""Unified executor interface: Planner selects executors by name; executors act on pages and return results."""

from dataclasses import dataclass, field
from typing import Protocol

from reflexarc.data.schema import Cost, ExecStatus, PrimitiveStep
from reflexarc.rollout.env_client import EnvHandle


@dataclass(frozen=True)
class ExecutorCard:
    """Executor capability summary rendered into the Planner's system prompt."""

    name: str
    description: str
    # Weak page features, e.g. has_iframe, has_canvas, shadow_root
    weak_on: tuple[str, ...] = ()
    est_step_latency_s: float = 1.0
    est_step_cost_usd: float = 0.0

    def render(self) -> str:
        weak = f"; weak on: {', '.join(self.weak_on)}" if self.weak_on else ""
        return (
            f"- {self.name}: {self.description} (~{self.est_step_latency_s:g}s/step, "
            f"${self.est_step_cost_usd:.4f}{weak})"
        )


@dataclass
class ExecRequest:
    subgoal: str
    max_steps: int
    deadline_s: float


@dataclass
class ExecResult:
    status: ExecStatus
    # Executor's self-reported conclusion; should not be trusted directly
    message: str = ""
    steps: list[PrimitiveStep] = field(default_factory=list)
    latency_s: float = 0.0
    cost: Cost = field(default_factory=Cost)
    # Non-empty indicates an infrastructure error (upstream unavailable, budget exceeded, env lost),
    # distinct from execution failure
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
