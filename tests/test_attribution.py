import pytest

from reflexarc.data.attribution import attribute, summarize
from reflexarc.data.schema import Episode, ExecutorCall, Failure, PlannerTurn


def turn(
    executor=None,
    subgoal="发货",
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
        (episode([], failure=Failure(category="env", reason="Reset 失败")), "env", "Reset 失败"),
        (episode([turn("vision", status="error", error="upstream_unavailable")]), "env", "upstream_unavailable"),
        (episode([turn("dom"), FINISH]), "exec", "dom 误报完成"),
        (
            episode([turn("dom", status="step_limit"), turn("vision", after={"m": True}), FINISH]),
            "exec",
            "vision 误报完成：任务 checks 未通过",
        ),
        (
            episode(
                [
                    turn("dom", status="step_limit"),
                    turn("vision", after={"m": True}),
                    turn("vision", subgoal="保存", status="step_limit", before={"m": True}, after={"m": True}),
                ]
            ),
            "exec",
            "换执行器后完成",
        ),
        (episode([turn("vision", status="step_limit")]), "exec", "vision 没完成"),
        (
            episode([turn("dom", status="claimed_done", after={"m": True}, features=CANVAS), FINISH]),
            "plan",
            "派给了 dom",
        ),
        (episode([turn("dom", features=CANVAS, before={}, after={}), FINISH]), "plan", "派给了 dom"),
        (episode([turn("dom", features=CANVAS), FINISH]), "plan", "派给了 dom"),
        (episode([turn("vision", after={"m": True}, subgoal=s) for s in ("a", "a", "a")]), "plan", "子目标重复"),
        (episode([turn("vision", after={"m": True}), FINISH]), "exec", "误报完成：任务 checks 未通过"),
        (
            episode(
                [
                    turn("vision", status="claimed_done", after={"m": True}),
                    turn("dom", status="gave_up", after={"m": True}),
                    FINISH,
                ]
            ),
            "plan",
            "就 finish",
        ),
        (
            episode([turn("vision", after={"m": True}), turn(action={"action": "abort", "reason": "找不到入口"})]),
            "plan",
            "主动放弃：找不到入口",
        ),
        (
            episode([turn("vision", after={"m": True}), turn(action={"action": "dispatch"})]),
            "unattributed",
            "规则都不符合",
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
