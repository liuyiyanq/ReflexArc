"""失败归因（架构文档 9.2）：按规则表从上到下匹配，命中即停。

env   环境异常：基础设施类 error_code（实例失效、上游不可用、超预算、envd 报错），不进训练
exec  执行错误：执行器误报完成（自报完成但没有推进任何里程碑，或自报完成后随即 finish 而任务未通过）、
        执行器没完成而同一子目标换执行器后成功、
      执行器没完成且没有推进里程碑
plan  规划错误：没达成全部 checks 就 finish、把 iframe / Canvas / Shadow DOM 页面派给快执行器、
      连续 3 回合子目标重复、主动 abort、回合用完
unattributed  以上都不符合，交给强模型离线判断并人工抽检
"""

from collections import Counter
from collections.abc import Iterable

from reflexarc.data.schema import Episode, Failure, PlannerTurn

FAST_EXECUTORS = {"dom", "jev"}
ENV_PREFIXES = ("env_", "upstream_unavailable", "budget_exceeded")


def advanced(t: PlannerTurn) -> bool:
    """这一回合是否推进了至少一个里程碑。"""
    return any(v and not t.milestones_before.get(k, False) for k, v in t.milestones_after.items())


def has_milestones(t: PlannerTurn) -> bool:
    return bool(t.milestones_before or t.milestones_after)


def misrouted(executor: str, f: dict) -> bool:
    """把含 iframe / Canvas / Shadow DOM 的页面派给了快执行器。"""
    return executor in FAST_EXECUTORS and bool(f.get("has_iframe") or f.get("has_canvas") or f.get("shadow_root_count"))


def attribute(ep: Episode) -> Failure | None:
    if ep.success:
        return None
    turns = ep.turns
    calls = [(i, t, t.exec_call) for i, t in enumerate(turns) if t.exec_call]

    # 环境异常
    if ep.failure and ep.failure.category == "env":
        return ep.failure
    for i, _, c in calls:
        if c.error_code and c.error_code.startswith(ENV_PREFIXES):
            return Failure(category="env", reason=f"基础设施错误 {c.error_code}", turn_index=i)

    # 执行错误
    last = turns[-1].action if turns else None
    if calls and last and last.get("action") == "finish":
        i, t, c = calls[-1]
        # 最后一次执行器自报完成、Planner 随即 finish，而环境判定未完成：执行器误报完成（Verifier 最需要的负样本）
        # 页面本来就不适合快执行器时，这是路由问题，交给后面的规划错误规则
        if c.status == "claimed_done" and i == len(turns) - 2 and not misrouted(c.executor, t.features):
            return Failure(category="exec", reason=f"{c.executor} 误报完成：任务 checks 未通过", turn_index=i)
    for i, t, c in calls:
        if (
            c.status == "claimed_done"
            and has_milestones(t)
            and not advanced(t)
            and not misrouted(c.executor, t.features)
        ):
            return Failure(
                category="exec", reason=f"{c.executor} 误报完成：「{c.subgoal[:40]}」没有推进任何里程碑", turn_index=i
            )
    for i, t, c in calls:
        if c.status == "claimed_done":
            continue
        later = [(j, u) for j, u, d in calls if j > i and d.subgoal == c.subgoal and d.executor != c.executor]
        if any(u.exec_call.status == "claimed_done" and (advanced(u) or not has_milestones(u)) for _, u in later):
            return Failure(
                category="exec", reason=f"{c.executor} 没完成「{c.subgoal[:40]}」，换执行器后完成", turn_index=i
            )
        if has_milestones(t) and not advanced(t):
            return Failure(category="exec", reason=f"{c.executor} 没完成「{c.subgoal[:40]}」：{c.status}", turn_index=i)

    # 规划错误
    for i, t, c in calls:
        if misrouted(c.executor, t.features):
            return Failure(
                category="plan", reason=f"把含 iframe / Canvas / Shadow DOM 的页面派给了 {c.executor}", turn_index=i
            )
    subgoals = [c.subgoal for _, _, c in calls]
    for k in range(len(subgoals) - 2):
        if subgoals[k] == subgoals[k + 1] == subgoals[k + 2]:
            return Failure(category="plan", reason="连续 3 回合子目标重复", turn_index=calls[k + 2][0])
    if last and last.get("action") == "finish":
        return Failure(category="plan", reason="没达成全部 checks 就 finish", turn_index=len(turns) - 1)
    if last and last.get("action") == "abort":
        return Failure(category="plan", reason=f"主动放弃：{last.get('reason', '')[:60]}", turn_index=len(turns) - 1)
    if ep.failure and ep.failure.category == "plan":
        return ep.failure
    return Failure(category="unattributed", reason="规则都不符合")


def summarize(episodes: Iterable[Episode]) -> tuple[Counter, list[tuple[Episode, Failure]]]:
    """返回各类别计数（成功记为 success）和全部失败样本。"""
    counts: Counter = Counter()
    failures = []
    for ep in episodes:
        f = attribute(ep)
        counts[f.category if f else "success"] += 1
        if f:
            failures.append((ep, f))
    return counts, failures
