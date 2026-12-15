import pytest

from reflexarc.data.attribution import attribute, summarize
from reflexarc.data.schema import Episode, ExecutorCall, Failure, PlannerTurn


def turn(
    executor=None,
    subgoal="Ship",
    status="claimed_done",
    error=None,
    before=None,
    after=None,
    features=None,
    action=None,
) -> PlannerTurn:
    call = ExecutorCall(executor=executor, subgoal=subgoal, status=status, error_code=error) if executor else None
    act = action or (
        {"action": "dispatch", "executor": executor, "subgoal": subgoal} if executor else {"action": "finish"}
    )
    return PlannerTurn(
        observation_ref="x",
        action=act,
        exec_call=call,
        features=features or {},
        milestones_before=before if before is not None else {"m": False},
        milestones_after=(after if after is not None else {"m": False}) if executor else {},
    )


def episode(turns, success=False, failure=None) -> Episode:
    return Episode(
        episode_id="e",
        task_id="t.a.b",
        seed=0,
        split="dev",
        env_version="v",
        code_commit="c",
        model_ckpt="p",
        success=success,
        turns=turns,
        failure=failure,
    )


FINISH = turn()
CANVAS = {"has_canvas": True}


@pytest.mark.parametrize(
    "ep, want_category, want_reason",
    [
        (episode([turn("dom"), FINISH], success=True), None, None),
        (episode([], failure=Failure(category="env", reason="Reset failed")), "env", "Reset failed"),
        (episode([turn("vision", status="error", error="upstream_unavailable")]), "env", "upstream_unavailable"),
        (episode([turn("dom"), FINISH]), "exec", "dom falsely claimed done"),
        (
            episode([turn("dom", status="step_limit"), turn("vision", after={"m": True}), FINISH]),
            "exec",
            "vision falsely claimed done: task checks failed",
        ),
        (
            episode(
                [
                    turn("dom", status="step_limit"),
                    turn("vision", after={"m": True}),
                    turn("vision", subgoal="Save", status="step_limit", before={"m": True}, after={"m": True}),
                ]
            ),
            "exec",
            "succeeded after switching executor",
        ),
        (episode([turn("vision", status="step_limit")]), "exec", "vision did not complete"),
        (
            episode([turn("dom", status="claimed_done", after={"m": True}, features=CANVAS), FINISH]),
            "plan",
            "to dom",
        ),
        (episode([turn("dom", features=CANVAS, before={}, after={}), FINISH]), "plan", "to dom"),
        (episode([turn("dom", features=CANVAS), FINISH]), "plan", "to dom"),
        (
            episode([turn("vision", after={"m": True}, subgoal=s) for s in ("a", "a", "a")]),
            "plan",
            "repeated identical subgoal",
        ),
        (episode([turn("vision", after={"m": True}), FINISH]), "exec", "falsely claimed done: task checks failed"),
        (
            episode(
                [
                    turn("vision", status="claimed_done", after={"m": True}),
                    turn("dom", status="gave_up", after={"m": True}),
                    FINISH,
                ]
            ),
            "plan",
            "called finish",
        ),
        (
            episode([turn("vision", after={"m": True}), turn(action={"action": "abort", "reason": "entry not found"})]),
            "plan",
            "aborted: entry not found",
        ),
        (
            episode([turn("vision", after={"m": True}), turn(action={"action": "dispatch"})]),
            "unattributed",
            "matched no attribution rule",
        ),
    ],
)
def test_attribute(ep, want_category, want_reason) -> None:
    f = attribute(ep)
    assert (f.category if f else None) == want_category
    if want_reason:
        assert want_reason in f.reason


def test_summarize() -> None:
    eps = [
        episode([turn("dom"), FINISH], success=True),
        episode([turn("dom"), FINISH]),
        episode([turn("vision", status="gave_up")]),
    ]
    counts, failures = summarize(eps)
    assert counts == {"success": 1, "exec": 2}
    assert len(failures) == 2
