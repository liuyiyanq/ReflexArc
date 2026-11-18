from pathlib import Path

from reflexarc.data.pipeline import (
    REDACTED,
    action_signature,
    compact,
    connect,
    dedupe,
    redact_episode,
    secret_values,
)
from reflexarc.data.schema import Cost, Episode, ExecutorCall, PlannerTurn, PrimitiveStep

FAKE_TS_KEY = "tsk_live_9f8e7d6c5b4a3f2e1d0c"
FAKE_OR_KEY = "sk-or-v1-0123456789abcdef0123456789abcdef"


def ep(eid: str, seed: int = 0, clicks: tuple[str, ...] = ("3",), msg: str = "完成", success: bool = True) -> Episode:
    steps = [PrimitiveStep(action="click", target=c) for c in clicks]
    turn = PlannerTurn(
        observation_ref="abc",
        action={"action": "dispatch", "executor": "dom", "subgoal": "发货"},
        exec_call=ExecutorCall(
            executor="dom", subgoal="发货", status="claimed_done", message=msg, cost=Cost(api_usd=0.001), steps=steps
        ),
    )
    return Episode(
        episode_id=eid,
        task_id="shop.order.ship_by_no_001",
        seed=seed,
        split="train",
        env_version="tpl_shop_v1",
        code_commit="c",
        model_ckpt="rule-router",
        success=success,
        reward={"wall_s": 10.0},
        turns=[turn],
    )


def test_redaction_removes_injected_keys() -> None:
    leaky = ep(
        "e1",
        msg=f"请求失败：Authorization: Bearer {FAKE_OR_KEY} key={FAKE_TS_KEY} cookie=session=abcdef123456",
    )
    secrets = secret_values({"TYPESAFE_API_KEY": FAKE_TS_KEY, "HOME": "/Users/x", "SHORT_KEY": "abc"})
    assert secrets == [FAKE_TS_KEY], "只收集名字像密钥且足够长的环境变量"
    clean = redact_episode(leaky, secrets)
    dumped = clean.model_dump_json()
    assert FAKE_OR_KEY not in dumped and FAKE_TS_KEY not in dumped and "session=abcdef123456" not in dumped
    assert REDACTED in clean.turns[0].exec_call.message
    assert clean.turns[0].exec_call.subgoal == "发货", "正常内容不受影响"


def test_dedupe() -> None:
    eps = [
        ep("a", seed=0, clicks=("3",)),
        ep("b", seed=0, clicks=("3",)),  # 与 a 动作序列相同
        ep("c", seed=1, clicks=("3",)),  # seed 不同，保留
        ep("d", seed=0, clicks=("4",)),  # 动作不同，保留
        ep("e", seed=0, clicks=("3",), msg="另一种自述"),  # 自述不同但动作相同，去掉
    ]
    assert action_signature(eps[0]) == action_signature(eps[1]) != action_signature(eps[3])
    assert [e.episode_id for e in dedupe(eps)] == ["a", "c", "d"]


def test_compact_and_query(tmp_path: Path) -> None:
    eps = [ep("a"), ep("b"), ep("c", seed=1, success=False, msg=FAKE_OR_KEY)]
    stats = compact(eps, tmp_path, secrets=[])
    assert stats == {"input": 3, "kept": 2, "turns": 2}
    con = connect(tmp_path)
    assert con.sql("SELECT count(*), sum(success::INT) FROM episodes").fetchall()[0] == (2, 1)
    assert con.sql("SELECT executor, steps FROM turns WHERE episode_id = 'c'").fetchall()[0] == ("dom", 1)
    raw = con.sql("SELECT raw FROM episodes WHERE episode_id = 'c'").fetchall()[0][0]
    assert FAKE_OR_KEY not in raw and Episode.model_validate_json(raw).seed == 1
    assert compact(eps, tmp_path / "rl", secrets=[], dedup=False)["kept"] == 3
