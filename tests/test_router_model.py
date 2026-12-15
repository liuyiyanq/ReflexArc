import asyncio
import json

from reflexarc.data.schema import Episode, ExecutorCall, PlannerTurn
from reflexarc.data.tasks import TaskSpec
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.eval.router_model import cross_fit, fit_predict, samples_from
from reflexarc.executors.base import ExecutorCard
from reflexarc.planner.prompt import PlannerContext
from reflexarc.rollout.policy import ScoredRouter


def make(task: str, canvas: bool, success: bool, executor: str = "jev") -> Episode:
    turn = PlannerTurn(
        observation_ref="x",
        features={"has_canvas": canvas, "interactive_count": 10},
        exec_call=ExecutorCall(executor=executor, subgoal="s", status="claimed_done"),
    )
    return Episode(
        episode_id=task,
        task_id=task,
        seed=0,
        split="dev",
        env_version="v",
        code_commit="c",
        model_ckpt="all-fast",
        success=success,
        turns=[turn],
    )


def test_cross_fit_learns_canvas_signal() -> None:
    tasks, eps = {}, []
    for i in range(20):
        canvas = i % 2 == 0
        tid = f"app.t.{i}"
        tasks[tid] = TaskSpec(
            id=tid, app="a", fixture="f", instruction=("view chart" if canvas else "fill form") + str(i), max_turns=4
        )
        eps.append(make(tid, canvas, success=not canvas))
    eps.append(make("app.t.0", True, False, executor="vision"))  # first turn is not a fast executor; excluded
    samples = samples_from(eps, tasks)
    assert len(samples) == 20
    scores, auc = cross_fit(samples)
    assert auc > 0.9
    assert scores["app.t.1"] > 0.5 > scores["app.t.0"]


def test_fit_predict_ignores_target_labels() -> None:
    tasks, train, targets = {}, [], []
    for i in range(20):
        canvas = i % 2 == 0
        tid = f"app.t.{i}"
        tasks[tid] = TaskSpec(
            id=tid, app="a", fixture="f", instruction=("view chart" if canvas else "fill form") + str(i), max_turns=4
        )
        (train if i < 16 else targets).append(make(tid, canvas, success=not canvas if i < 16 else canvas))
    scores = fit_predict(samples_from(train, tasks), samples_from(targets, tasks))
    assert set(scores) == {"app.t.16", "app.t.17", "app.t.18", "app.t.19"}
    assert scores["app.t.17"] > 0.5 > scores["app.t.16"]


def test_scored_router_first_dispatch() -> None:
    cards = [ExecutorCard(name="jev", description=""), ExecutorCard(name="vision", description="")]
    router = ScoredRouter(scores={"fill form": 0.8, "view chart": 0.2}, tau=0.5)
    for instruction, want in [("fill form", "jev"), ("view chart", "vision"), ("unseen", "vision")]:
        ctx = PlannerContext(cards=cards, instruction=instruction)
        d = asyncio.run(router.decide(ctx, pb.Observation(), None))
        assert json.loads(d.text)["executor"] == want
    assert router.name == "score-router@0.5"
