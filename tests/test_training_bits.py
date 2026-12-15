"""Pure-logic unit tests for training components: reward function, Verifier metrics/calibration, and SFT masks.

Parts depending on torch are skipped when the `train` extra is not installed (e.g., CI).
"""

import pytest

from reflexarc.data.schema import Cost, Episode, ExecutorCall, Failure, PlannerTurn, PrimitiveStep, VerifierOutput
from reflexarc.rl.reward import (
    LatencyModel,
    References,
    RewardConfig,
    advantages,
    env_milestone_fraction,
    group_rewards,
    load_refs,
    milestone_fraction,
    reward,
    save_refs,
)


def ep(task="t", success=True, steps=3, usd=0.002, executor="dom", invalid=0, env=False, probs=None) -> Episode:
    turns = [
        PlannerTurn(
            observation_ref="x",
            action={"action": "dispatch"},
            exec_call=ExecutorCall(
                executor=executor,
                subgoal="s",
                status="claimed_done",
                latency_s=2.0 * steps,
                cost=Cost(api_usd=usd),
                steps=[PrimitiveStep(action="click")] * steps,
            ),
            verifier=VerifierOutput(p_done=0.9, milestone_probs=probs or {}),
        )
    ]
    turns += [PlannerTurn(observation_ref="x", raw_action="garbage") for _ in range(invalid)]
    return Episode(
        episode_id="e",
        task_id=task,
        seed=0,
        split="train",
        env_version="v",
        code_commit="c",
        model_ckpt="p",
        success=success,
        turns=turns,
        failure=Failure(category="env", reason="x") if env else None,
    )


def test_reward_config_constraint() -> None:
    RewardConfig()
    with pytest.raises(ValueError):
        RewardConfig(lambda_t=0.3, lambda_c=0.2)
    with pytest.raises(ValueError):
        RewardConfig(milestone_source="planner")


def test_refs_roundtrip(tmp_path) -> None:
    lat = LatencyModel(step_s={"jev": 1.5}, planner_turn_s=2.0)
    refs = References(t_ref={"t": 7.0}, c_ref={"t": 0.002})
    save_refs(tmp_path / "refs.json", lat, refs, {"source": "x"})
    assert load_refs(tmp_path / "refs.json") == (lat, refs)


def test_reward_terms() -> None:
    cfg = RewardConfig()
    lat = LatencyModel(step_s={"dom": 2.0, "vision": 5.0}, planner_turn_s=1.0)
    refs = References(t_ref={"t": 7.0}, c_ref={"t": 0.002})
    # Same duration and cost as baseline: 1 - 0.1 - 0.1
    assert reward(ep(), cfg, lat, refs) == pytest.approx(0.8)
    # Full milestone completion adds alpha: uses envd milestones by default, or Verifier milestone probs
    reached = ep()
    reached.turns[0].milestones_after = {"a": True, "b": False}
    reached.turns.append(reached.turns[0].model_copy(update={"milestones_after": {"a": False, "b": True}}))
    assert env_milestone_fraction(reached) == 1.0
    assert env_milestone_fraction(ep()) == 0.0
    vcfg = RewardConfig(milestone_source="verifier")
    assert reward(ep(probs={"a": 0.9, "b": 0.7}), vcfg, lat, refs) == pytest.approx(0.9)
    assert reward(ep(probs={"a": 0.9, "b": 0.7}), cfg, lat, refs) == pytest.approx(0.8)
    # Faster and cheaper scores higher; penalties cap at 2x baseline
    assert reward(ep(steps=1, usd=0.001), cfg, lat, refs) > 0.8
    assert reward(ep(steps=100, usd=1.0), cfg, lat, refs) == pytest.approx(1 - 0.2 - 0.2)
    # Format penalty is capped; best failed episode still scores below worst successful episode
    worst_success = reward(ep(steps=100, usd=1.0, invalid=10), cfg, lat, refs)
    best_failure = reward(ep(success=False, steps=1, usd=0.0, probs={"a": 1.0}), vcfg, lat, refs)
    assert worst_success == pytest.approx(0.5) and best_failure < worst_success
    assert reward(ep(env=True), cfg, lat, refs) is None


def test_latency_and_groups() -> None:
    lat = LatencyModel.fit([ep(steps=2), ep(steps=4, executor="vision")], planner_turn_s=1.5)
    assert lat.step_s == {"dom": 2.0, "vision": 2.0}
    assert lat.estimate(ep(steps=3)) == pytest.approx(1.5 + 6.0)
    cfg = RewardConfig()
    refs = References.fit([ep(executor="vision"), ep(executor="vision", steps=5)], lat, cfg)
    assert refs.t_ref["t"] == pytest.approx(1.5 + 2.0 * 4)
    group = [ep(), ep(success=False), ep(env=True), ep(env=True)]
    assert len(group_rewards(group, cfg, lat, refs)) == 2
    assert group_rewards([ep(), ep(env=True), ep(env=True), ep(env=True)], cfg, lat, refs) is None
    assert milestone_fraction(ep(probs={"a": 0.2}), 0.5) == 0.0


def test_advantages() -> None:
    adv = advantages([1.0, 0.0, 0.0, 1.0])
    assert adv == pytest.approx([1.0, -1.0, -1.0, 1.0])
    assert advantages([0.5, 0.5]) == [0.0, 0.0]


def test_verifier_metrics() -> None:
    torch = pytest.importorskip("torch")
    from reflexarc.verifier.labels import VerifierSample
    from reflexarc.verifier.train import ece, fit_temperature, metrics, split_by_task

    m = metrics([0.9, 0.8, 0.2, 0.7], [1, 0, 0, 1], 0.5)
    assert m["accuracy"] == 0.75 and m["false_complete_rate"] == 0.5
    assert ece([1.0, 0.0], [1, 0]) == 0.0
    # Overconfident logits: fitted temperature should be > 1
    logits = torch.tensor([6.0, 6.0, -6.0, -6.0, 6.0, -6.0])
    labels = torch.tensor([1.0, 0.0, 0.0, 1.0, 1.0, 0.0])
    assert fit_temperature(logits, labels) > 1.0

    def s(task: str) -> VerifierSample:
        return VerifierSample("i", "e", 0, task, "", "", "dom", "claimed_done", "", "a", "b", label=1)

    train, val = split_by_task([s(t) for t in "aabbccddee"], 0.2, 0)
    assert {x.task_id for x in train}.isdisjoint({x.task_id for x in val}) and len(val) == 2


def test_eval_report() -> None:
    torch = pytest.importorskip("torch")
    from reflexarc.verifier.labels import VerifierSample
    from reflexarc.verifier.train import eval_report

    def s(status: str, source: str, label: int) -> VerifierSample:
        return VerifierSample("i", "e", 0, "t", "", "", "jev", status, "", "a", "b", label=label, label_source=source)

    samples = [
        s("claimed_done", "task", 1),
        s("claimed_done", "teacher", 0),
        s("step_limit", "teacher", 1),
        s("step_limit", "teacher", 1),
    ]
    # Last positive sample has negative logit -> misclassified
    r = eval_report(samples, torch.tensor([5.0, -5.0, 5.0, -0.5]), 2.0, 0.5)
    assert r["calibrated"]["n"] == 4 and r["calibrated"]["accuracy"] == 0.75
    assert set(r["by_source"]) == {"task", "teacher"} and r["by_source"]["teacher"]["n"] == 3
    assert r["step_limit_teacher_done"]["n"] == 2 and r["step_limit_teacher_done"]["accuracy"] == 0.5
    # Blindly trusting executor: false-complete negative and step_limit positives are all wrong
    assert r["trust_executor"]["accuracy"] == 0.25


def test_select_efficient() -> None:
    pytest.importorskip("torch")
    from reflexarc.planner.sft import select_efficient

    lat = LatencyModel(step_s={"dom": 1.0}, planner_turn_s=1.0)
    eps = [ep(task="a", steps=s) for s in (5, 1, 3, 2)] + [ep(task="b", steps=4), ep(task="c", success=False)]
    kept = select_efficient(eps, lat, 0.5)
    assert [(e.task_id, len(e.turns[0].exec_call.steps)) for e in kept] == [("a", 1), ("a", 2), ("b", 4)]


def test_sft_conversation_and_mask() -> None:
    pytest.importorskip("torch")
    from reflexarc.executors.base import ExecutorCard
    from reflexarc.planner.sft import assistant_mask, conversation

    cards = [ExecutorCard(name="dom", description="d")]
    good = ep()
    good.turns[0].prompt_text = "Task: Ship"
    conv = conversation(good, cards)
    assert [m["role"] for m in conv["messages"]] == ["system", "user", "assistant"]
    assert conv["images"] == ["x"] and conv["messages"][1]["content"][-1] == {"type": "image"}, (
        "text before screenshot, matching RL"
    )
    assert conversation(ep(success=False), cards) is None
    assert conversation(ep(), cards) is None, "drop episodes missing prompt text"
    # 1 2 3 represents "<|im_start|>assistant\n", and 9 represents <|im_end|>
    ids = [7, 1, 2, 3, 5, 6, 9, 8, 1, 2, 3, 4, 9]
    assert assistant_mask(ids, [1, 2, 3], 9) == [0, 0, 0, 0, 1, 1, 1, 0, 0, 0, 0, 1, 1]


@pytest.mark.parametrize("with_message", [True, False])
def test_build_prompt(with_message: bool) -> None:
    pytest.importorskip("peft")
    from reflexarc.verifier.labels import VerifierSample
    from reflexarc.verifier.model import build_prompt

    s = VerifierSample(
        "i",
        "e",
        0,
        "t",
        "Change priority",
        "Set to Low",
        "jev",
        "claimed_done",
        "Successfully changed to Low",
        "a",
        "b",
    )
    prompt = build_prompt(s, with_message)
    assert "Executor self-report: claimed_done" in prompt
    assert ("Successfully changed to Low" in prompt) is with_message
