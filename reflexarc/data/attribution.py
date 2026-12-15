"""Failure attribution (architecture doc section 9.2): rules are matched top-to-bottom, stopping at the first hit.

env   Environment failure: infrastructure error_code (lost instance, upstream unavailable, budget exceeded,
      envd error); excluded from training.
exec  Execution error: executor falsely claimed done (claimed_done without advancing any milestone, or claimed_done
      followed immediately by finish while the task failed), executor failed on a subgoal that succeeded after
      switching executors, or executor failed without advancing any milestone.
plan  Planning error: called finish before all checks passed, dispatched an iframe / Canvas / Shadow DOM page
      to a fast executor, repeated the same subgoal for 3 consecutive turns, explicitly aborted, or exhausted turns.
unattributed  Matches none of the rules above; handed to a strong model offline with manual spot checks.
"""

from collections import Counter
from collections.abc import Iterable

from reflexarc.data.schema import Episode, Failure, PlannerTurn

FAST_EXECUTORS = {"dom", "jev"}
ENV_PREFIXES = ("env_", "upstream_unavailable", "budget_exceeded")


def advanced(t: PlannerTurn) -> bool:
    """Whether this turn advanced at least one milestone."""
    return any(v and not t.milestones_before.get(k, False) for k, v in t.milestones_after.items())


def has_milestones(t: PlannerTurn) -> bool:
    return bool(t.milestones_before or t.milestones_after)


def misrouted(executor: str, f: dict) -> bool:
    """Dispatched a page containing iframe / Canvas / Shadow DOM to a fast executor."""
    return executor in FAST_EXECUTORS and bool(f.get("has_iframe") or f.get("has_canvas") or f.get("shadow_root_count"))


def attribute(ep: Episode) -> Failure | None:
    if ep.success:
        return None
    turns = ep.turns
    calls = [(i, t, t.exec_call) for i, t in enumerate(turns) if t.exec_call]

    # Environment failure
    if ep.failure and ep.failure.category == "env":
        return ep.failure
    for i, _, c in calls:
        if c.error_code and c.error_code.startswith(ENV_PREFIXES):
            return Failure(category="env", reason=f"infrastructure error {c.error_code}", turn_index=i)

    # Execution error
    last = turns[-1].action if turns else None
    if calls and last and last.get("action") == "finish":
        i, t, c = calls[-1]
        # Last executor self-reported done and Planner immediately finished, yet env verification failed:
        # false completion (the most valuable hard negative for the Verifier).
        # If the page was unsuitable for a fast executor to begin with, treat it as a routing issue under plan rules.
        if c.status == "claimed_done" and i == len(turns) - 2 and not misrouted(c.executor, t.features):
            return Failure(
                category="exec", reason=f"{c.executor} falsely claimed done: task checks failed", turn_index=i
            )
    for i, t, c in calls:
        if (
            c.status == "claimed_done"
            and has_milestones(t)
            and not advanced(t)
            and not misrouted(c.executor, t.features)
        ):
            return Failure(
                category="exec",
                reason=f"{c.executor} falsely claimed done: '{c.subgoal[:40]}' advanced no milestones",
                turn_index=i,
            )
    for i, t, c in calls:
        if c.status == "claimed_done":
            continue
        later = [(j, u) for j, u, d in calls if j > i and d.subgoal == c.subgoal and d.executor != c.executor]
        if any(u.exec_call.status == "claimed_done" and (advanced(u) or not has_milestones(u)) for _, u in later):
            return Failure(
                category="exec",
                reason=f"{c.executor} did not complete '{c.subgoal[:40]}'; succeeded after switching executor",
                turn_index=i,
            )
        if has_milestones(t) and not advanced(t):
            return Failure(
                category="exec", reason=f"{c.executor} did not complete '{c.subgoal[:40]}': {c.status}", turn_index=i
            )

    # Planning error
    for i, t, c in calls:
        if misrouted(c.executor, t.features):
            return Failure(
                category="plan",
                reason=f"dispatched page with iframe / Canvas / Shadow DOM to {c.executor}",
                turn_index=i,
            )
    subgoals = [c.subgoal for _, _, c in calls]
    for k in range(len(subgoals) - 2):
        if subgoals[k] == subgoals[k + 1] == subgoals[k + 2]:
            return Failure(
                category="plan", reason="repeated identical subgoal for 3 consecutive turns", turn_index=calls[k + 2][0]
            )
    if last and last.get("action") == "finish":
        return Failure(category="plan", reason="called finish before all checks passed", turn_index=len(turns) - 1)
    if last and last.get("action") == "abort":
        return Failure(category="plan", reason=f"aborted: {last.get('reason', '')[:60]}", turn_index=len(turns) - 1)
    if ep.failure and ep.failure.category == "plan":
        return ep.failure
    return Failure(category="unattributed", reason="matched no attribution rule")


def summarize(episodes: Iterable[Episode]) -> tuple[Counter, list[tuple[Episode, Failure]]]:
    """Return counts per category (successes recorded as 'success') and all failed episodes."""
    counts: Counter = Counter()
    failures = []
    for ep in episodes:
        f = attribute(ep)
        counts[f.category if f else "success"] += 1
        if f:
            failures.append((ep, f))
    return counts, failures
