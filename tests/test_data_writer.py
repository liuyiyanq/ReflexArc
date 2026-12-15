from pathlib import Path

from reflexarc.data.schema import (
    Cost,
    Episode,
    ExecutorCall,
    Failure,
    PlannerTurn,
    PrimitiveStep,
    VerifierOutput,
)
from reflexarc.data.writer import SCREENSHOT_DIR, TrajectoryWriter, read_episodes, screenshot_path


def make_episode(writer: TrajectoryWriter, episode_id: str) -> Episode:
    ref = writer.put_screenshot(b"\x89PNG fake screenshot")
    return Episode(
        episode_id=episode_id,
        task_id="shop.refund.partial.017",
        seed=7,
        split="train",
        env_version="shop_v1",
        code_commit="abc123",
        model_ckpt="planner-sft-0",
        success=False,
        verify_details=[{"index": 0, "type": "sql", "passed": False, "detail": "0 != 1"}],
        reward={"outcome": 0.0, "process": 0.25},
        failure=Failure(category="exec", reason="executor falsely claimed done", turn_index=1),
        turns=[
            PlannerTurn(
                observation_ref=ref,
                prompt_tokens=1200,
                completion_tokens=40,
                action={"type": "dispatch", "executor": "jev", "subgoal": "Open order"},
                exec_call=ExecutorCall(
                    executor="jev",
                    subgoal="Open order",
                    status="claimed_done",
                    message="Opened",
                    latency_s=3.2,
                    est_latency_s=4.0,
                    cost=Cost(api_usd=0.0002, input_tokens=750, output_tokens=14),
                    steps=[PrimitiveStep(action="click", target="12", latency_s=0.4)],
                ),
                verifier=VerifierOutput(p_done=0.91, milestone_probs={"open_order": 0.95}),
            ),
            PlannerTurn(observation_ref=ref, raw_action="non-JSON output"),
        ],
    )


def test_episode_roundtrip(tmp_path: Path) -> None:
    writer = TrajectoryWriter(tmp_path)
    episodes = [make_episode(writer, "ep-1"), make_episode(writer, "ep-2")]
    for ep in episodes:
        writer.write(ep)

    assert list(read_episodes(tmp_path)) == episodes


def test_same_screenshot_stored_once(tmp_path: Path) -> None:
    writer = TrajectoryWriter(tmp_path)
    a = writer.put_screenshot(b"same")
    b = writer.put_screenshot(b"same")
    c = writer.put_screenshot(b"different")

    assert a == b != c
    assert screenshot_path(tmp_path, a).read_bytes() == b"same"
    assert len(list((tmp_path / SCREENSHOT_DIR).rglob("*.png"))) == 2
    assert not list((tmp_path / SCREENSHOT_DIR).rglob("*.tmp"))
