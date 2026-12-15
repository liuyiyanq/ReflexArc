import json

import pytest

from reflexarc.data.schema import PrimitiveStep, VerifierOutput
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult, ExecutorCard
from reflexarc.planner.actions import Abort, ActionParseError, Dispatch, Finish, parse_action
from reflexarc.planner.prompt import ContextLimitError, PlannerContext, TurnFeedback, clip_lines, text_tokens

CARDS = [
    ExecutorCard(
        name="jev", description="Reads control list and acts by index; fast and cheap", weak_on=("iframe", "canvas")
    ),
    ExecutorCard(
        name="vision",
        description="Acts by coordinates from screenshots; handles iframes and Canvas",
        est_step_latency_s=3,
    ),
]
EXECUTORS = {"jev", "vision"}


def obs(url: str, ax: str = 'button "Ship"', png: bytes = b"\x89PNG fake") -> pb.Observation:
    return pb.Observation(
        url=url,
        title="Orders - Store Admin",
        screenshot=png,
        ax_tree=ax,
        features=pb.PageFeatures(interactive_count=12),
    )


def test_history_is_append_only_prefix() -> None:
    ctx = PlannerContext(cards=CARDS, instruction="Mark order 20260308-0001 as shipped.")
    snapshots = []
    ctx.add_observation(obs("http://app/"))
    snapshots.append(json.dumps(ctx.messages(), ensure_ascii=False))
    feedbacks = [
        TurnFeedback(
            executor="jev",
            subgoal="Open order 20260308-0001",
            result=ExecResult(status="claimed_done", message="Opened", steps=[PrimitiveStep(action="click")]),
            verifier=VerifierOutput(p_done=0.93, milestone_probs={"open_order": 0.95}),
        ),
        TurnFeedback(parse_error="Not valid JSON"),
        TurnFeedback(executor="vision", subgoal="Click Ship", result=ExecResult(status="error", error_code="env_lost")),
    ]
    outputs = [
        '{"action":"dispatch","executor":"jev","subgoal":"Open order"}',
        "just saying something",
        '{"action":"finish"}',
    ]
    for out, fb in zip(outputs, feedbacks, strict=True):
        ctx.add_action(out)
        ctx.add_observation(obs("http://app/orders/20260308-0001"), fb)
        cur = json.dumps(ctx.messages(), ensure_ascii=False)
        prev = snapshots[-1]
        assert cur.startswith(prev[:-1]), "each turn's message list must be a prefix of the next turn's"
        snapshots.append(cur)

    msgs = ctx.messages()
    assert [m["role"] for m in msgs] == ["system"] + ["user", "assistant"] * 3 + ["user"]
    assert "jev: Reads control list" in msgs[0]["content"] and "weak on: iframe, canvas" in msgs[0]["content"]
    first = msgs[1]["content"][0]["text"]
    assert first.startswith("Task: Mark order 20260308-0001 as shipped.")
    assert msgs[1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,")
    second = msgs[3]["content"][0]["text"]
    assert "Task:" not in second
    assert 'jev ran "Open order 20260308-0001", status claimed_done, 1 steps' in second
    assert "Subgoal completion estimate: 0.93; milestones: open_order=0.95" in second
    assert "Previous turn output was invalid" in msgs[5]["content"][0]["text"]
    assert "error env_lost" in msgs[7]["content"][0]["text"]


def test_same_task_same_prefix() -> None:
    """Different rollouts of the same task share the exact same system prompt and first user message."""
    a = PlannerContext(cards=CARDS, instruction="Task A")
    b = PlannerContext(cards=CARDS, instruction="Task A")
    a.add_observation(obs("http://app/"))
    b.add_observation(obs("http://app/"))
    assert a.messages() == b.messages()


def test_context_limit() -> None:
    ctx = PlannerContext(cards=CARDS, instruction="x", max_tokens=1500)
    ctx.add_observation(obs("http://app/"))
    with pytest.raises(ContextLimitError):
        for _ in range(20):
            ctx.add_action('{"action":"dispatch","executor":"jev","subgoal":"Next page"}')
            ctx.add_observation(obs("http://app/", ax="StaticText " * 50))
    assert ctx.tokens <= 1500


@pytest.mark.parametrize(
    "text, want",
    [
        (
            '{"action":"dispatch","executor":"jev","subgoal":"Open order","max_steps":4}',
            Dispatch("jev", "Open order", 4),
        ),
        (
            '{"action":"dispatch","executor":"vision","subgoal":" Click bar chart "}',
            Dispatch("vision", "Click bar chart", 6),
        ),
        ('```json\n{"action":"finish","answer":"Guangzhou"}\n```', Finish("Guangzhou")),
        ('{"action":"finish","answer":"Guangzhou"}\n```', Finish("Guangzhou")),
        ('{"action":"finish","answer":12846.5}', Finish("12846.5")),
        ('{"action":"finish"}', Finish("")),
        ('{"action":"abort","reason":"Page is missing entry point"}', Abort("Page is missing entry point")),
    ],
)
def test_parse_action_valid(text, want) -> None:
    assert parse_action(text, EXECUTORS) == want


@pytest.mark.parametrize(
    "text, want_msg",
    [
        ("", "Output is empty"),
        ("Sure, I will open the order first", "Not valid JSON"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x"} and then more', "Not valid JSON"),
        ('["dispatch"]', "JSON object"),
        ('{"action":"click"}', "action must be"),
        ('{"action":"dispatch","executor":"browser","subgoal":"x"}', "executor must be"),
        ('{"action":"dispatch","executor":"jev"}', "missing subgoal"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":0}', "max_steps"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":true}', "max_steps"),
        ('{"action":"dispatch","executor":"jev","subgoal":"x","max_steps":"5"}', "max_steps"),
        ('{"action":"finish","answer":["a"]}', "answer"),
        ('{"action":"abort"}', "missing reason"),
        ('{"action":"finish","answer":"x","confidence":0.9}', "Unexpected fields"),
    ],
)
def test_parse_action_invalid(text, want_msg) -> None:
    with pytest.raises(ActionParseError, match=want_msg):
        parse_action(text, EXECUTORS)


def test_clip_lines() -> None:
    assert clip_lines("a\nb", 100) == "a\nb"
    text = "\n".join(f"Button line {i}" for i in range(200))
    out = clip_lines(text, 100)
    assert text_tokens(out.rsplit("\n", 1)[0]) <= 100
    assert out.startswith("Button line 0") and out.endswith("more lines omitted)")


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
    ctx = PlannerContext(cards=[], instruction="Task A")
    before = ctx.messages()[0]["content"]
    asyncio.run(
        TeacherPolicy(gw, hints={"Task A": "Reference plan: inspect first, then update"}).decide(
            ctx, pb.Observation(), None
        )
    )
    assert gw.sent[0]["content"].endswith("Reference plan: inspect first, then update")
    assert ctx.messages()[0]["content"] == before
