"""GRPO reward function (architecture doc sections 7.3, 8.2).

  R = S − λ_t · min(T / T_ref, 2) − λ_c · min(C / C_ref, 2) + α · M − F

S comes from envd Verify; T is estimated as (median executor step latency × steps + planner turns × median
turn latency) rather than wall-clock time to avoid external API jitter; C is API spend plus GPU-second cost;
T_ref and C_ref are per-task medians under the "all-vision" baseline; M is the fraction of milestones reached;
F is the format-error penalty. Episodes that fail due to environment issues receive no reward and are excluded;
groups with fewer than G/2 valid episodes remaining are discarded.

By default, M uses the milestone outcomes returned by envd Observe (milestone_source="env"): milestones are
predefined in the task spec, accurate, and free; the current Verifier outputs only subgoal p_done rather than
milestone probabilities.
"""

import json
import statistics
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path

from reflexarc.data.schema import Episode
from reflexarc.rollout.loop import episode_cost


@dataclass(frozen=True)
class RewardConfig:
    lambda_t: float = 0.1
    lambda_c: float = 0.1
    alpha: float = 0.1
    # Per-invalid-output penalty and cap
    format_penalty: float = 0.05
    format_penalty_cap: float = 0.1
    gpu_usd_per_s: float = 0.0002
    milestone_threshold: float = 0.5
    # "env": envd milestone results; "verifier": Verifier milestone probabilities
    milestone_source: str = "env"

    def __post_init__(self) -> None:
        if self.milestone_source not in ("env", "verifier"):
            raise ValueError(f"Unknown milestone_source: {self.milestone_source}")
        # Minimum possible reward for a successful episode must exceed maximum possible reward for a failed episode
        worst_success = 1 - 2 * (self.lambda_t + self.lambda_c) - self.format_penalty_cap
        if worst_success <= self.alpha:
            raise ValueError(
                f"Reward weights violate ordering constraint: "
                f"min success {worst_success:.2f} <= max failure {self.alpha:.2f}"
            )


@dataclass
class LatencyModel:
    """Median per-step executor latency and per-turn Planner latency, used to estimate episode duration."""

    step_s: dict[str, float] = field(default_factory=dict)
    planner_turn_s: float = 1.0

    @classmethod
    def fit(cls, episodes: list[Episode], planner_turn_s: float = 1.0) -> "LatencyModel":
        per: dict[str, list[float]] = defaultdict(list)
        for ep in episodes:
            for t in ep.turns:
                c = t.exec_call
                if c and c.steps:
                    per[c.executor].append(c.latency_s / len(c.steps))
        return cls({k: statistics.median(v) for k, v in per.items()}, planner_turn_s)

    def estimate(self, ep: Episode) -> float:
        total = len(ep.turns) * self.planner_turn_s
        for t in ep.turns:
            c = t.exec_call
            if c:
                total += self.step_s.get(c.executor, 1.0) * max(1, len(c.steps))
        return total


@dataclass
class References:
    """Per-task median latency and cost under the all-vision baseline."""

    t_ref: dict[str, float]
    c_ref: dict[str, float]

    @classmethod
    def fit(cls, vision_baseline: list[Episode], latency: LatencyModel, cfg: RewardConfig) -> "References":
        ts, cs = defaultdict(list), defaultdict(list)
        for ep in vision_baseline:
            ts[ep.task_id].append(latency.estimate(ep))
            cs[ep.task_id].append(cost_of(ep, cfg))
        return cls({k: statistics.median(v) for k, v in ts.items()}, {k: statistics.median(v) for k, v in cs.items()})


def cost_of(ep: Episode, cfg: RewardConfig) -> float:
    c = episode_cost(ep)
    return c.api_usd + c.gpu_s * cfg.gpu_usd_per_s


def milestone_fraction(ep: Episode, threshold: float) -> float:
    """Fraction of milestones reached according to the Verifier: counted as reached if any turn exceeds threshold."""
    reached: dict[str, bool] = {}
    for t in ep.turns:
        if t.verifier:
            for k, p in t.verifier.milestone_probs.items():
                reached[k] = reached.get(k, False) or p >= threshold
    return sum(reached.values()) / len(reached) if reached else 0.0


def env_milestone_fraction(ep: Episode) -> float:
    """Fraction of milestones reached according to envd: counted as reached if achieved after any turn."""
    reached: dict[str, bool] = {}
    for t in ep.turns:
        for k, ok in t.milestones_after.items():
            reached[k] = reached.get(k, False) or ok
    return sum(reached.values()) / len(reached) if reached else 0.0


def save_refs(path: Path, latency: LatencyModel, refs: References, meta: dict) -> None:
    obj = {"meta": meta, "latency": asdict(latency), "t_ref": refs.t_ref, "c_ref": refs.c_ref}
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=1, sort_keys=True) + "\n")


def load_refs(path: Path) -> tuple[LatencyModel, References]:
    obj = json.loads(path.read_text())
    return LatencyModel(**obj["latency"]), References(obj["t_ref"], obj["c_ref"])


def is_env_failure(ep: Episode) -> bool:
    return bool(ep.failure and ep.failure.category == "env")


def reward(ep: Episode, cfg: RewardConfig, latency: LatencyModel, refs: References) -> float | None:
    """Reward for a single episode; returns None on environment failure (excluded rather than scored 0)."""
    if is_env_failure(ep):
        return None
    s = 1.0 if ep.success else 0.0
    t_ref = refs.t_ref.get(ep.task_id) or latency.estimate(ep) or 1.0
    c_ref = refs.c_ref.get(ep.task_id) or 1e-6
    t_term = min(latency.estimate(ep) / t_ref, 2.0)
    c_term = min(cost_of(ep, cfg) / c_ref, 2.0)
    invalid = sum(1 for t in ep.turns if t.action is None)
    f = min(invalid * cfg.format_penalty, cfg.format_penalty_cap)
    m = env_milestone_fraction(ep) if cfg.milestone_source == "env" else milestone_fraction(ep, cfg.milestone_threshold)
    return s - cfg.lambda_t * t_term - cfg.lambda_c * c_term + cfg.alpha * m - f


def group_rewards(
    group: list[Episode], cfg: RewardConfig, latency: LatencyModel, refs: References
) -> list[float] | None:
    """Group of G episodes sharing task and seed: drop env failures; return None to discard if fewer than G/2 remain."""
    kept = [r for ep in group if (r := reward(ep, cfg, latency, refs)) is not None]
    if len(kept) < len(group) / 2:
        return None
    return kept


def advantages(rewards: list[float]) -> list[float]:
    """GRPO within-group normalized advantages; returns all zeros if all rewards in the group are equal."""
    mean = statistics.fmean(rewards)
    std = statistics.pstdev(rewards)
    return [0.0 if std < 1e-8 else (r - mean) / std for r in rewards]
