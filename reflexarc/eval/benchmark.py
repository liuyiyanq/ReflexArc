"""Benchmarking: run batches over (task set x config x repeats), aggregate metrics, and render Markdown reports.

Metric definitions follow architecture doc section 10: success rate (envd Verify with 95% CI),
wall-clock median / P90, cost per task, vision call share, and environment reset latency median / P99.
"""

import math
import statistics
from collections import defaultdict
from dataclasses import dataclass, field

from reflexarc.data.schema import Episode
from reflexarc.data.tasks import TaskSpec
from reflexarc.rollout.loop import episode_cost


@dataclass
class Summary:
    config: str
    episodes: int
    success: int
    ci_low: float
    ci_high: float
    wall_p50: float
    wall_p90: float
    cost_mean_usd: float
    cost_total_usd: float
    vision_calls: int
    exec_calls: int
    reset_p50: float | None
    reset_p99: float | None
    env_failures: int
    by_tag: dict[str, tuple[int, int]] = field(default_factory=dict)
    by_task: dict[str, tuple[int, int]] = field(default_factory=dict)

    @property
    def rate(self) -> float:
        return self.success / self.episodes if self.episodes else 0.0

    @property
    def vision_share(self) -> float:
        return self.vision_calls / self.exec_calls if self.exec_calls else 0.0


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """Wilson 95% confidence interval for success rate; more reliable than normal approximation on small samples."""
    if n == 0:
        return 0.0, 0.0
    p = k / n
    denom = 1 + z * z / n
    center = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, center - half), min(1.0, center + half)


def quantile(xs: list[float], q: float) -> float:
    s = sorted(xs)
    return s[min(len(s) - 1, math.ceil(q * len(s)) - 1)] if s else 0.0


def summarize(config: str, episodes: list[Episode], tasks: dict[str, TaskSpec]) -> Summary:
    n, k = len(episodes), sum(e.success for e in episodes)
    lo, hi = wilson(k, n)
    walls = [e.reward.get("wall_s", 0.0) for e in episodes]
    resets = [e.reward["reset_s"] for e in episodes if "reset_s" in e.reward]
    costs = [episode_cost(e).api_usd for e in episodes]
    calls = [t.exec_call for e in episodes for t in e.turns if t.exec_call]
    by_tag: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    by_task: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for e in episodes:
        by_task[e.task_id][0] += e.success
        by_task[e.task_id][1] += 1
        for tag in tasks[e.task_id].tags if e.task_id in tasks else ():
            by_tag[tag][0] += e.success
            by_tag[tag][1] += 1
    return Summary(
        config=config,
        episodes=n,
        success=k,
        ci_low=lo,
        ci_high=hi,
        wall_p50=statistics.median(walls) if walls else 0.0,
        wall_p90=quantile(walls, 0.9),
        cost_mean_usd=statistics.mean(costs) if costs else 0.0,
        cost_total_usd=sum(costs),
        vision_calls=sum(c.executor == "vision" for c in calls),
        exec_calls=len(calls),
        reset_p50=statistics.median(resets) if resets else None,
        reset_p99=quantile(resets, 0.99) if resets else None,
        env_failures=sum(1 for e in episodes if e.failure and e.failure.category == "env"),
        by_tag={t: (v[0], v[1]) for t, v in sorted(by_tag.items())},
        by_task={t: (v[0], v[1]) for t, v in sorted(by_task.items())},
    )


def render_markdown(title: str, summaries: list[Summary], meta: dict[str, str]) -> str:
    lines = [f"# {title}", ""]
    lines += [f"- {k}: {v}" for k, v in meta.items()]
    lines += [
        "",
        "## Overview",
        "",
        "| Config | Success Rate | 95% CI | Wall-Clock Median | Wall-Clock P90 | Cost per Task | Vision Call Share "
        "| Reset Latency P50 / P99 | Env Failures |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summaries:
        reset = f"{s.reset_p50:.2f}s / {s.reset_p99:.2f}s" if s.reset_p50 is not None else "—"
        lines.append(
            f"| {s.config} | {s.success}/{s.episodes} ({s.rate:.0%}) | {s.ci_low:.0%}–{s.ci_high:.0%} "
            f"| {s.wall_p50:.1f}s | {s.wall_p90:.1f}s | ${s.cost_mean_usd:.4f} "
            f"| {s.vision_calls}/{s.exec_calls} ({s.vision_share:.0%}) | {reset} | {s.env_failures} |"
        )
    tags = sorted({t for s in summaries for t in s.by_tag})
    if tags:
        lines += ["", "## By Task Tag", "", "| Tag | " + " | ".join(s.config for s in summaries) + " |"]
        lines.append("|---|" + "---|" * len(summaries))
        for t in tags:
            cells = [f"{s.by_tag[t][0]}/{s.by_tag[t][1]}" if t in s.by_tag else "—" for s in summaries]
            lines.append(f"| {t} | " + " | ".join(cells) + " |")
    task_ids = sorted({t for s in summaries for t in s.by_task})
    lines += ["", "## By Task", "", "| Task | " + " | ".join(s.config for s in summaries) + " |"]
    lines.append("|---|" + "---|" * len(summaries))
    for t in task_ids:
        cells = [f"{s.by_task[t][0]}/{s.by_task[t][1]}" if t in s.by_task else "—" for s in summaries]
        lines.append(f"| {t} | " + " | ".join(cells) + " |")
    return "\n".join(lines) + "\n"
