import asyncio
from pathlib import Path

from reflexarc.data.schema import Episode, ExecutorCall, Failure, PlannerTurn
from reflexarc.data.tasks import TaskSpec
from reflexarc.data.writer import TrajectoryWriter
from reflexarc.executors.gateway import ChatResult
from reflexarc.verifier.labels import (
    build_samples,
    parse_teacher,
    read_jsonl,
    spot_check_sample,
    teacher_label,
    write_jsonl,
)

TASK = TaskSpec(id="t.a.b", app="a", fixture="f", instruction="Ship the order", max_turns=6)


def call_turn(ref, subgoal, status="claimed_done", before=None, after=None, executor="dom") -> PlannerTurn:
    return PlannerTurn(
        observation_ref=ref,
        action={"action": "dispatch"},
        exec_call=ExecutorCall(executor=executor, subgoal=subgoal, status=status, message="Done"),
        milestones_before=before or {"open": False, "shipped": False},
        milestones_after=after or {"open": False, "shipped": False},
    )


def finish(ref) -> PlannerTurn:
    return PlannerTurn(observation_ref=ref, action={"action": "finish"})


def ep(eid, turns, success, failure=None) -> Episode:
    return Episode(
        episode_id=eid,
        task_id="t.a.b",
        seed=0,
        split="dev",
        env_version="f",
        code_commit="c",
        model_ckpt="p",
        success=success,
        turns=turns,
        failure=failure,
    )


def test_build_samples_label_sources() -> None:
    eps = [
        # Whole task dispatched at once: use final verdict; executor claimed done but failed -> hard negative
        ep("e1", [call_turn("s1", "Ship the order"), finish("s2")], success=False),
        # Multi-step: first turn advanced a milestone -> positive; second turn matched no milestone -> await teacher
        ep(
            "e2",
            [
                call_turn("s1", "Open order", after={"open": True, "shipped": False}),
                call_turn(
                    "s2",
                    "Scroll to bottom",
                    before={"open": True, "shipped": False},
                    after={"open": True, "shipped": False},
                ),
                finish("s3"),
            ],
            success=False,
        ),
        # Environment failures are excluded; final dispatch without a post-execution observation is also excluded
        ep("e3", [call_turn("s1", "x")], success=False, failure=Failure(category="env", reason="x")),
        ep("e4", [call_turn("s1", "Open order")], success=False),
    ]
    samples = build_samples(eps, {"t.a.b": TASK})
    got = [(s.sample_id, s.label, s.label_source, s.hard_negative, s.before_ref, s.after_ref) for s in samples]
    assert got == [
        ("e1:0", 0, "task", True, "s1", "s2"),
        ("e2:0", 1, "milestone", False, "s1", "s2"),
        ("e2:1", None, "", False, "s2", "s3"),
    ]
    assert samples[1].milestones_after == {"open": True, "shipped": False}


class FakeTeacher:
    def __init__(self, answers):
        self.answers = list(answers)
        self.prompts = []

    async def chat(self, role, messages, max_tokens=600, temperature=0.0):
        self.prompts.append(messages)
        return ChatResult(text=self.answers.pop(0), input_tokens=1, output_tokens=1, cost_usd=0, latency_s=0)


def test_teacher_label_and_roundtrip(tmp_path: Path) -> None:
    w = TrajectoryWriter(tmp_path)
    refs = [w.put_screenshot(b"png-%d" % i) for i in range(3)]
    e = ep(
        "e",
        [call_turn(refs[0], "Scroll"), call_turn(refs[1], "Scroll again", status="gave_up"), finish(refs[2])],
        success=False,
    )
    samples = build_samples([e], {"t.a.b": TASK})
    assert [s.label for s in samples] == [None, None]
    teacher = FakeTeacher(["No, nothing changed", "Hmm"])
    assert asyncio.run(teacher_label(samples, teacher, tmp_path)) == 1
    assert (samples[0].label, samples[0].label_source, samples[0].hard_negative) == (0, "teacher", True)
    assert samples[1].label is None, "unparseable answers remain unlabeled"
    content = teacher.prompts[0][0]["content"]
    assert "Subgoal: Scroll" in content[0]["text"] and content[1]["image_url"]["url"].startswith("data:image/png")
    write_jsonl(samples, tmp_path / "s.jsonl")
    assert read_jsonl(tmp_path / "s.jsonl") == samples


def test_parse_and_spot_check() -> None:
    assert [parse_teacher(t) for t in ("Yes", "No.", "Maybe")] == [1, 0, None]
    eps = [ep(f"e{i}", [call_turn("a", "Scroll"), finish("b")], success=False) for i in range(100)]
    other_task = TaskSpec(id="t.a.b", app="a", fixture="f", instruction="Other", max_turns=4)
    samples = build_samples(eps, {"t.a.b": other_task})
    for s in samples:
        s.label, s.label_source = 1, "teacher"
    assert len(spot_check_sample(samples, ratio=0.05, minimum=30)) == 30
    assert len(spot_check_sample(samples[:10], minimum=30)) == 10
