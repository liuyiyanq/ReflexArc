import pytest

from reflexarc.data.schema import Cost, Episode, ExecutorCall, Failure, PlannerTurn
from reflexarc.data.tasks import TaskSpec
from reflexarc.eval.benchmark import render_markdown, summarize, wilson

TASKS = {
    "a.x.1": TaskSpec(id="a.x.1", app="a", fixture="tpl_a", instruction="", max_turns=4, tags=("form",)),
    "a.x.2": TaskSpec(id="a.x.2", app="a", fixture="tpl_a", instruction="", max_turns=4, tags=("form", "modal")),
}


def ep(
    task: str, success: bool, wall: float, executors: list[str], usd: float, reset: float, env_fail=False
) -> Episode:
    turns = [
        PlannerTurn(
            observation_ref="x",
            exec_call=ExecutorCall(executor=e, subgoal="s", status="claimed_done", cost=Cost(api_usd=usd)),
        )
        for e in executors
    ]
    return Episode(
        episode_id="e",
        task_id=task,
        seed=0,
        split="bench",
        env_version="v",
        code_commit="c",
        model_ckpt="m",
        success=success,
        reward={"wall_s": wall, "reset_s": reset},
        turns=turns,
        failure=Failure(category="env", reason="x") if env_fail else None,
    )


@pytest.mark.parametrize(
    "k, n, lo, hi",
    [(0, 10, 0.0, 0.278), (10, 10, 0.722, 1.0), (26, 30, 0.703, 0.947), (0, 0, 0.0, 0.0)],
)
def test_wilson(k, n, lo, hi) -> None:
    got = wilson(k, n)
    assert got[0] == pytest.approx(lo, abs=0.002)
    assert got[1] == pytest.approx(hi, abs=0.002)


def test_summarize_and_render() -> None:
    eps = [
        ep("a.x.1", True, 10, ["jev"], 0.001, 0.5),
        ep("a.x.1", False, 30, ["jev", "vision"], 0.002, 1.5),
        ep("a.x.2", True, 20, ["vision"], 0.003, 0.7),
        ep("a.x.2", False, 5, [], 0.0, 4.0, env_fail=True),
    ]
    s = summarize("rule-router", eps, TASKS)
    assert (s.success, s.episodes) == (2, 4)
    assert s.wall_p50 == 15 and s.wall_p90 == 30
    assert s.cost_total_usd == pytest.approx(0.008) and s.cost_mean_usd == pytest.approx(0.002)
    assert (s.vision_calls, s.exec_calls) == (2, 4)
    assert s.reset_p50 == pytest.approx(1.1) and s.reset_p99 == 4.0
    assert s.env_failures == 1
    assert s.by_tag == {"form": (2, 4), "modal": (1, 2)}
    assert s.by_task == {"a.x.1": (1, 2), "a.x.2": (1, 2)}

    md = render_markdown("M2 Baseline Report", [s], {"Task set": "2 tasks"})
    assert md.startswith("# M2 Baseline Report")
    assert "| rule-router | 2/4 (50%) |" in md
    assert "| 2/4 (50%) | 2/4 (50%)" not in md
    assert "| modal | 1/2 |" in md and "| a.x.2 | 1/2 |" in md
    assert "| 2/4 (50%) | 15%–85% | 15.0s | 30.0s | $0.0020 | 2/4 (50%) | 1.10s / 4.00s | 1 |" in md
