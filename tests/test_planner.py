import json

import pytest

from reflexarc.data.schema import PrimitiveStep, VerifierOutput
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult, ExecutorCard
from reflexarc.planner.actions import Abort, ActionParseError, Dispatch, Finish, parse_action
from reflexarc.planner.prompt import ContextLimitError, PlannerContext, TurnFeedback, clip_lines, text_tokens

CARDS = [
    ExecutorCard(name="jev", description="读控件列表、按编号操作，快且便宜", weak_on=("iframe", "canvas")),
    ExecutorCard(name="vision", description="看截图按坐标操作，能处理 iframe 和 Canvas", est_step_latency_s=3),
]
EXECUTORS = {"jev", "vision"}


def obs(url: str, ax: str = 'button "发货"', png: bytes = b"\x89PNG fake") -> pb.Observation:
    return pb.Observation(
        url=url,
        title="订单 - 店铺后台",
        screenshot=png,
        ax_tree=ax,
        features=pb.PageFeatures(interactive_count=12),
    )


def test_history_is_append_only_prefix() -> None:
    ctx = PlannerContext(cards=CARDS, instruction="把订单 20260308-0001 标记为已发货。")
    snapshots = []
    ctx.add_observation(obs("http://app/"))
    snapshots.append(json.dumps(ctx.messages(), ensure_ascii=False))
    feedbacks = [
        TurnFeedback(
            executor="jev",
            subgoal="打开订单 20260308-0001",
            result=ExecResult(status="claimed_done", message="已打开", steps=[PrimitiveStep(action="click")]),
            verifier=VerifierOutput(p_done=0.93, milestone_probs={"open_order": 0.95}),
        ),
        TurnFeedback(parse_error="不是合法的 JSON"),
        TurnFeedback(executor="vision", subgoal="点击发货", result=ExecResult(status="error", error_code="env_lost")),
    ]
    outputs = ['{"action":"dispatch","executor":"jev","subgoal":"打开订单"}', "随便说点什么", '{"action":"finish"}']
    for out, fb in zip(outputs, feedbacks, strict=True):
        ctx.add_action(out)
        ctx.add_observation(obs("http://app/orders/20260308-0001"), fb)
        cur = json.dumps(ctx.messages(), ensure_ascii=False)
        prev = snapshots[-1]
        assert cur.startswith(prev[:-1]), "每回合的消息列表都是上一回合的前缀"
        snapshots.append(cur)

    msgs = ctx.messages()
    assert [m["role"] for m in msgs] == ["system"] + ["user", "assistant"] * 3 + ["user"]
    assert "jev：读控件列表" in msgs[0]["content"] and "不擅长：iframe、canvas" in msgs[0]["content"]
    first = msgs[1]["content"][0]["text"]
    assert first.startswith("任务：把订单 20260308-0001 标记为已发货。")
    assert msgs[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    second = msgs[3]["content"][0]["text"]
    assert "任务：" not in second
    assert "jev 执行「打开订单 20260308-0001」，状态 claimed_done，1 步" in second
    assert "子目标完成度估计：0.93；里程碑：open_order=0.95" in second
    assert "上一回合的输出不合法" in msgs[5]["content"][0]["text"]
    assert "错误 env_lost" in msgs[7]["content"][0]["text"]


def test_same_task_same_prefix() -> None:
    """同一任务的不同 rollout，system prompt 和首条用户消息完全相同。"""
    a = PlannerContext(cards=CARDS, instruction="任务 A")
    b = PlannerContext(cards=CARDS, instruction="任务 A")
    a.add_observation(obs("http://app/"))
    b.add_observation(obs("http://app/"))
    assert a.messages() == b.messages()


def test_context_limit() -> None:
    ctx = PlannerContext(cards=CARDS, instruction="x", max_tokens=1500)
    ctx.add_observation(obs("http://app/"))
    with pytest.raises(ContextLimitError):
        for _ in range(20):
            ctx.add_action('{"action":"dispatch","executor":"jev","subgoal":"翻页"}')
            ctx.add_observation(obs("http://app/", ax="StaticText " * 50))
    assert ctx.tokens <= 1500


@pytest.mark.parametrize(
    "text, want",
    [
        ('{"action":"dispatch","executor":"jev","subgoal":"打开订单","max_steps":4}', Dispatch("jev", "打开订单", 4)),
        ('{"action":"dispatch","executor":"vision","subgoal":" 点击柱状图 "}', Dispatch("vision", "点击柱状图", 6)),
        ('```json\n{"action":"finish","answer":"广州"}\n```', Finish("广州")),
        ('{"action":"finish","answer":"广州"}\n```', Finish("广州")),
        ('{"action":"finish","answer":12846.5}', Finish("12846.5")),
        ('{"action":"finish"}', Finish("")),
        ('{"action":"abort","reason":"页面缺少入口"}', Abort("页面缺少入口")),
    ],
)
def test_parse_action_valid(text, want) -> None:
    assert parse_action(text, EXECUTORS) == want


@pytest.mark.parametrize(
    "text, want_msg",
    [
        ("", "输出为空"),
        ("好的，我先打开订单", "不是合法的 JSON"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x"} 然后再说', "不是合法的 JSON"),
        ('["dispatch"]', "JSON 对象"),
        ('{"action":"click"}', "action 须是"),
        ('{"action":"dispatch","executor":"browser","subgoal":"x"}', "executor 须是"),
        ('{"action":"dispatch","executor":"jev"}', "缺少 subgoal"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":0}', "max_steps"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":true}', "max_steps"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":"5"}', "max_steps"),
        ('{"action":"finish","answer":["a"]}', "answer"),
        ('{"action":"abort"}', "缺少 reason"),
        ('{"action":"finish","answer":"x","confidence":0.9}', "多余的字段"),
    ],
)
def test_parse_action_invalid(text, want_msg) -> None:
    with pytest.raises(ActionParseError, match=want_msg):
        parse_action(text, EXECUTORS)


def test_clip_lines() -> None:
    assert clip_lines("a\nb", 100) == "a\nb"
    text = "\n".join(f"按钮 第{i}行" for i in range(200))
    out = clip_lines(text, 100)
    assert text_tokens(out.rsplit("\n", 1)[0]) <= 100
    assert out.startswith("按钮 第0行") and out.endswith("行，已省略）")


def test_teacher_hint_not_in_context() -> None:
    import asyncio

    from reflexarc.rollout.policy import TeacherPolicy

    class FakeGateway:
        def __init__(self) -> None:
            self.sent = None

        async def chat(self, role, messages, max_tokens, temperature):
            self.sent = messages

            class R:
                text, input_tokens, output_tokens, cost_usd = '{"action": "abort", "reason": "x"}', 1, 1, 0.0

            return R()

    gw = FakeGateway()
    ctx = PlannerContext(cards=[], instruction="任务A")
    before = ctx.messages()[0]["content"]
    asyncio.run(TeacherPolicy(gw, hints={"任务A": "参考计划：先查后改"}).decide(ctx, pb.Observation(), None))
    assert gw.sent[0]["content"].endswith("参考计划：先查后改")
    assert ctx.messages()[0]["content"] == before
