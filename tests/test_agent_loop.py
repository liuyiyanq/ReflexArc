import asyncio
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from reflexarc.data.schema import Cost, VerifierOutput
from reflexarc.data.tasks import TaskSpec, load_tasks
from reflexarc.data.writer import TrajectoryWriter, read_episodes
from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.executors.base import ExecResult, ExecutorCard
from reflexarc.executors.gateway import Gateway, GatewayConfig
from reflexarc.rollout.loop import AgentLoop, LoopConfig, episode_cost
from reflexarc.rollout.policy import Decision, RuleRouter, VerifierRouter
from reflexarc.rollout.runner import run_batch

TASK = TaskSpec(
    id="shop.order.ship_by_no_001", app="shop-admin", fixture="tpl_shop_v1", instruction="Ship", max_turns=4
)


class FakeEnv:
    def __init__(self, features: pb.PageFeatures, success: bool) -> None:
        self.features = features
        self.success = success
        self.answers: list[str] = []

    async def observe(self):
        return pb.Observation(
            url="http://app/", screenshot=b"\x89PNG-" + str(id(self)).encode(), features=self.features
        )

    async def verify(self, answer=""):
        self.answers.append(answer)
        return pb.VerifyResponse(
            success=self.success, checks=[pb.CheckResult(index=0, type="sql", passed=self.success)]
        )


class FakeClient:
    def __init__(self, features=None, success=True, fail_reset=False) -> None:
        self.features = features or pb.PageFeatures()
        self.success = success
        self.fail_reset = fail_reset
        self.active = 0
        self.max_active = 0
        self.released = 0

    @asynccontextmanager
    async def env(self, task_id, seed):
        if self.fail_reset:
            raise RuntimeError("no instance")
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            yield FakeEnv(self.features, self.success)
        finally:
            self.active -= 1
            self.released += 1


class FakeExecutor:
    def __init__(self, name: str, results: list[ExecResult]) -> None:
        self.name = name
        self.card = ExecutorCard(name=name, description=name)
        self.results = results
        self.calls: list[str] = []

    async def run(self, req, env):
        self.calls.append(req.subgoal)
        await asyncio.sleep(0.01)
        return self.results.pop(0) if self.results else ExecResult(status="claimed_done", message="Done")


def make_loop(tmp_path: Path, client, fast_results, vision_results, policy=None, verifier=None):
    gw = Gateway(GatewayConfig(platforms={}, roles={}))
    executors = {"jev": FakeExecutor("jev", fast_results), "vision": FakeExecutor("vision", vision_results)}
    loop = AgentLoop(
        client,
        policy or RuleRouter("rule"),
        executors,
        gw,
        TrajectoryWriter(tmp_path),
        verifier=verifier,
        cfg=LoopConfig(code_commit="test"),
    )
    return loop, executors


def done(msg="Done", usd=0.001):
    return ExecResult(status="claimed_done", message=msg, cost=Cost(api_usd=usd, input_tokens=100))


@pytest.mark.parametrize(
    "features, fast_results, vision_results, want_calls, want_failure",
    [
        (pb.PageFeatures(), [done()], [], ["jev"], None),
        (pb.PageFeatures(has_canvas=True), [], [done()], ["vision"], None),
        (pb.PageFeatures(), [ExecResult(status="step_limit")], [done()], ["jev", "vision"], None),
        (
            pb.PageFeatures(),
            [ExecResult(status="gave_up")],
            [ExecResult(status="step_limit")],
            ["jev", "vision"],
            "plan",
        ),
        (pb.PageFeatures(), [ExecResult(status="error", error_code="env_lost")], [], ["jev"], "env"),
    ],
)
def test_rule_router_episode(tmp_path, features, fast_results, vision_results, want_calls, want_failure) -> None:
    # Fake env verdict matches scenario: Verify also fails when the executor did not finish
    client = FakeClient(features=features, success=want_failure is None)
    loop, executors = make_loop(tmp_path, client, fast_results, vision_results)
    ep = asyncio.run(loop.run(TASK, seed=3))
    calls = [t.exec_call.executor for t in ep.turns if t.exec_call]
    assert calls == want_calls
    assert ep.success == (want_failure is None)
    assert (ep.failure.category if ep.failure else None) == want_failure
    assert client.released == 1
    assert list(read_episodes(tmp_path)) == [ep], "episode fully written"
    assert all(t.observation_ref for t in ep.turns)
    assert ep.turns[0].prompt_text.startswith("Task: Ship")
    if len(ep.turns) > 1:
        assert "Previous turn:" in ep.turns[1].prompt_text


def test_invalid_output_recorded(tmp_path) -> None:
    class Flaky:
        name = "flaky"

        def __init__(self) -> None:
            self.outputs = [
                "Let me check the page first",
                '{"action":"dispatch","executor":"jev","subgoal":"Ship"}',
                '{"action":"finish"}',
            ]

        async def decide(self, ctx, obs, last):
            return Decision(self.outputs.pop(0), prompt_tokens=1000, completion_tokens=20, cost_usd=0.002)

    loop, _ = make_loop(tmp_path, FakeClient(), [done(usd=0.001)], [], policy=Flaky())
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert ep.success
    assert ep.turns[0].raw_action == "Let me check the page first" and ep.turns[0].action is None
    assert ep.turns[1].action["executor"] == "jev"
    assert ep.turns[2].action == {"action": "finish", "answer": ""}
    assert episode_cost(ep).api_usd == pytest.approx(0.007)


def test_env_failure_is_recorded(tmp_path) -> None:
    loop, _ = make_loop(tmp_path, FakeClient(fail_reset=True), [], [])
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert not ep.success and ep.failure.category == "env"
    assert len(list(read_episodes(tmp_path))) == 1


def test_run_batch_concurrency(tmp_path) -> None:
    client = FakeClient()
    loop, _ = make_loop(tmp_path, client, [], [])
    tasks = [t for t in load_tasks().values() if t.app == "shop-admin"]
    assert len(tasks) == 30
    eps = asyncio.run(run_batch(loop, [(t, 0) for t in tasks], concurrency=8))
    assert len(eps) == 30
    assert client.max_active == 8
    assert client.released == 30 and client.active == 0
    assert {e.task_id for e in read_episodes(tmp_path)} == {t.id for t in tasks}


@pytest.mark.parametrize(
    "mode, features, want", [("fast", pb.PageFeatures(has_iframe=True), "jev"), ("vision", pb.PageFeatures(), "vision")]
)
def test_baseline_modes(tmp_path, mode, features, want) -> None:
    loop, _ = make_loop(tmp_path, FakeClient(features=features), [], [], policy=RuleRouter(mode))
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert ep.turns[0].exec_call.executor == want
    assert ep.model_ckpt == {"fast": "all-fast", "vision": "all-vision"}[mode]


class FakeVerifier:
    def __init__(self, probs: list[float]) -> None:
        self.probs = probs
        self.instructions: list[str] = []

    async def score(self, instruction, subgoal, before, after, result):
        self.instructions.append(instruction)
        return VerifierOutput(p_done=self.probs.pop(0))


@pytest.mark.parametrize(
    "fast_results, vision_results, probs, want_calls, want_answer",
    [
        ([done("Answer")], [], [0.9], ["jev"], "Answer"),
        ([done()], [done("Vision answer")], [0.2, 0.8], ["jev", "vision"], "Vision answer"),
        ([ExecResult(status="step_limit", message="Not done")], [], [0.8], ["jev"], "Not done"),
        ([ExecResult(status="error", error_code="timeout")], [done()], [0.9, 0.9], ["jev", "vision"], "Done"),
        ([done()], [done()], [0.3, 0.4], ["jev", "vision"], None),
    ],
)
def test_verifier_router(tmp_path, fast_results, vision_results, probs, want_calls, want_answer) -> None:
    client = FakeClient(features=pb.PageFeatures(has_canvas=True))
    verifier = FakeVerifier(list(probs))
    loop, _ = make_loop(
        tmp_path, client, fast_results, vision_results, policy=VerifierRouter(tau=0.5), verifier=verifier
    )
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert [t.exec_call.executor for t in ep.turns if t.exec_call] == want_calls, (
        "dispatches fast executor first by default regardless of page features"
    )
    assert [t.verifier.p_done for t in ep.turns if t.verifier] == pytest.approx(probs)
    assert verifier.instructions == [TASK.instruction] * len(want_calls)
    final = ep.turns[-1].action
    if want_answer is None:
        assert final["action"] == "abort" and ep.failure.category == "plan"
    else:
        assert final == {"action": "finish", "answer": want_answer}
    assert ep.model_ckpt == "verifier-router-fast@0.5"


@pytest.mark.parametrize(
    "features, fast_results, vision_results, probs, want_calls, want_action",
    [
        (pb.PageFeatures(has_canvas=True), [], [done()], [0.9], ["vision"], "finish"),
        (pb.PageFeatures(), [done()], [done()], [0.2, 0.8], ["jev", "vision"], "finish"),
        (pb.PageFeatures(has_canvas=True), [], [done(), done()], [0.2, 0.3], ["vision", "vision"], "abort"),
        (pb.PageFeatures(), [ExecResult(status="error", error_code="timeout")], [], [0.9], ["jev"], "abort"),
    ],
)
def test_verifier_router_rule_mode(tmp_path, features, fast_results, vision_results, probs, want_calls, want_action):
    """rule mode matches RuleRouter dispatch and retries, only judging completion via p_done."""
    loop, _ = make_loop(
        tmp_path,
        FakeClient(features=features),
        fast_results,
        vision_results,
        policy=VerifierRouter(mode="rule", tau=0.5),
        verifier=FakeVerifier(list(probs)),
    )
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert [t.exec_call.executor for t in ep.turns if t.exec_call] == want_calls
    assert ep.turns[-1].action["action"] == want_action


def test_verifier_router_veto(tmp_path) -> None:
    """veto mode: never finishes on step_limit even if p_done is high."""
    loop, _ = make_loop(
        tmp_path,
        FakeClient(),
        [ExecResult(status="step_limit")],
        [done()],
        policy=VerifierRouter(mode="rule", tau=0.5, veto=True),
        verifier=FakeVerifier([0.9, 0.9]),
    )
    ep = asyncio.run(loop.run(TASK, seed=1))
    assert [t.exec_call.executor for t in ep.turns if t.exec_call] == ["jev", "vision"]
    assert ep.model_ckpt == "verifier-router-rule-veto@0.5"
