"""GRPO 的奖励函数（架构文档 7.3、8.2）。

  R = S − λ_t · min(T / T_ref, 2) − λ_c · min(C / C_ref, 2) + α · M − F

S 取 envd Verify；T 用“执行器单步延迟中位数 × 步数 + Planner 回合数 × 回合延迟中位数”估算
（不用墙钟，避免外部 API 抖动带来噪声）；
C 是 API 花费加 GPU 秒数折算；T_ref、C_ref 是同一任务在“全程视觉”基线下的中位数；M 是已达成的里程碑比例；
F 是格式错误惩罚。因环境异常失败的轨迹不给分，直接剔除；一组剩下不足 G/2 条时整组丢弃。

M 默认用 envd 每次 Observe 返回的里程碑结果（milestone_source="env"）：里程碑是任务里预先写好的，
envd 的判定准确且没有额外开销；当前 Verifier 只输出子目标的 p_done，没有里程碑概率。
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
    # 每次非法输出扣的分和上限
    format_penalty: float = 0.05
    format_penalty_cap: float = 0.1
    gpu_usd_per_s: float = 0.0002
    milestone_threshold: float = 0.5
    # "env"：envd 的里程碑结果；"verifier"：Verifier 输出的里程碑概率
    milestone_source: str = "env"

    def __post_init__(self) -> None:
        if self.milestone_source not in ("env", "verifier"):
            raise ValueError(f"未知的 milestone_source：{self.milestone_source}")
        # 成功轨迹的最低奖励必须高于失败轨迹的最高奖励
        worst_success = 1 - 2 * (self.lambda_t + self.lambda_c) - self.format_penalty_cap
        if worst_success <= self.alpha:
            raise ValueError(f"奖励系数不满足约束：成功最低 {worst_success:.2f} 不高于失败最高 {self.alpha:.2f}")


@dataclass
class LatencyModel:
    """各执行器单步延迟和 Planner 每回合延迟的中位数，用来估算轨迹耗时。"""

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
    """每个任务在全程视觉基线下的中位耗时和成本。"""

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
    """Verifier 判定已达成的里程碑比例：任一回合概率超过阈值即算达成。"""
    reached: dict[str, bool] = {}
    for t in ep.turns:
        if t.verifier:
            for k, p in t.verifier.milestone_probs.items():
                reached[k] = reached.get(k, False) or p >= threshold
    return sum(reached.values()) / len(reached) if reached else 0.0


def env_milestone_fraction(ep: Episode) -> float:
    """envd 判定已达成的里程碑比例：任一回合执行后达成即算达成。"""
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
    """单条轨迹的奖励；环境异常返回 None（剔除，不算 0 分）。"""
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
    """一组 G 条同任务、同 seed 的轨迹：剔除环境异常；剩下不足 G/2 时整组丢弃（返回 None）。"""
    kept = [r for ep in group if (r := reward(ep, cfg, latency, refs)) is not None]
    if len(kept) < len(group) / 2:
        return None
    return kept


def advantages(rewards: list[float]) -> list[float]:
    """GRPO 组内归一化优势；组内奖励完全相同时优势为 0。"""
    mean = statistics.fmean(rewards)
    std = statistics.pstdev(rewards)
    return [0.0 if std < 1e-8 else (r - mean) / std for r in rewards]
