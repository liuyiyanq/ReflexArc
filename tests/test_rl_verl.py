"""verl-independent parts of RL-03: token recording, loss mask, episode-to-sample slicing, and env-aware advantage."""

import asyncio
import json

import pytest

pytest.importorskip("PIL")

import test_agent_loop  # noqa: E402
from test_agent_loop import TASK, FakeClient, done, make_loop  # noqa: E402

from reflexarc.env.v1 import env_pb2 as pb  # noqa: E402
from reflexarc.executors.base import ExecResult  # noqa: E402
from reflexarc.rl.verl_policy import TRUNCATED_ACTION, VerlPolicy, to_sample, to_verl_messages  # noqa: E402

DISPATCH = '{"action":"dispatch","executor":"jev","subgoal":"Ship","max_steps":4}'
FINISH = '{"action":"finish","answer":"done"}'


def encode(obj) -> list[int]:
    return list(json.dumps(obj, ensure_ascii=False, default=lambda _: "<image>").encode())


class FakeBackend:
    """Encode messages as JSON bytes into tokens; verify on merge that new messages start with previously seen ones
    (verl's token-merge invariant).
    """

    def __init__(self, outputs: list[str]) -> None:
        self.outputs = outputs
        self.image_counts: list[int] = []

    async def build_initial(self, messages, images):
        assert messages[-1]["role"] == "user"
        return [t for m in messages for t in encode(m)]

    async def merge_context(self, previous, messages, ids, mask):
        assert messages[: len(previous)] == previous, "context must be append-only"
        added = [t for m in messages[len(previous) :] for t in encode(m)]
        return ids + added, mask + [0] * len(added)

    async def merge_assistant(self, ids, new_ids, mask):
        return ids + new_ids, mask + [1] * len(new_ids)

    async def generate(self, ids, images):
        self.image_counts.append(len(images))
        return list(self.outputs.pop(0).encode())

    def decode(self, ids):
        return bytes(ids).decode()


def png(width: int = 4, height: int = 3) -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture(autouse=True)
def real_screenshots(monkeypatch) -> None:
    """Fake screenshots in Agent Loop tests are not valid PNGs; replace with real PNGs for image decoding."""

    async def observe(self):
        return pb.Observation(url="http://app/", screenshot=png(), features=self.features)

    monkeypatch.setattr(test_agent_loop.FakeEnv, "observe", observe)


def run_episode(tmp_path, outputs, fast_results, response_length=10_000, fail_reset=False):
    backend = FakeBackend(outputs)
    policy = VerlPolicy(backend, response_length=response_length)
    loop, _ = make_loop(tmp_path, FakeClient(fail_reset=fail_reset), fast_results, [], policy=policy)
    ep = asyncio.run(loop.run(TASK, seed=1))
    return ep, policy, backend


def test_mask_covers_only_planner_tokens(tmp_path) -> None:
    ep, policy, backend = run_episode(tmp_path, [DISPATCH, FINISH], [done()])
    assert ep.success and [t.action["action"] for t in ep.turns] == ["dispatch", "finish"]
    assert backend.image_counts == [1, 2], "all screenshots up to the current turn are passed to generate"
    n1, n2 = len(DISPATCH.encode()), len(FINISH.encode())
    observation = len(policy.mask) - n1 - n2
    assert observation > 0
    assert policy.mask == [1] * n1 + [0] * observation + [1] * n2
    response = policy.ids[-len(policy.mask) :]
    assert bytes(response[:n1]).decode() == DISPATCH and bytes(response[-n2:]).decode() == FINISH

    s = to_sample(policy, 0.9, response_length=10_000, fallback_ids=[7])
    assert s.prompt_ids + s.response_ids == policy.ids
    assert s.response_mask == policy.mask and s.reward == 0.9 and not s.env_failure


def test_truncation_ends_episode(tmp_path) -> None:
    n = len(DISPATCH.encode())
    ep, policy, backend = run_episode(tmp_path, [DISPATCH, FINISH], [done()], response_length=n + 5)
    assert policy.truncated
    assert ep.turns[-1].action["action"] == "abort"
    assert TRUNCATED_ACTION.encode() not in bytes(policy.ids), "synthetic abort action must not enter token sequence"
    assert policy.mask == [1] * n, "over-length observation must not be merged"
    assert len(policy.images) == backend.image_counts[-1] == 1, "screenshots roll back along with tokens"
    s = to_sample(policy, 0.0, response_length=n + 5, fallback_ids=[7])
    assert bytes(s.response_ids).decode() == DISPATCH and s.response_mask == [1] * n


def test_env_failure_sample(tmp_path) -> None:
    ep, policy, _ = run_episode(
        tmp_path, [DISPATCH], [ExecResult(status="error", error_code="env_lost")], response_length=10_000
    )
    assert ep.failure.category == "env"
    s = to_sample(policy, None, response_length=10_000, fallback_ids=[7])
    assert s.env_failure and s.reward == 0.0 and set(s.response_mask) == {0}

    ep, policy, _ = run_episode(tmp_path, [], [], fail_reset=True)
    s = to_sample(policy, None, response_length=10_000, fallback_ids=[5, 6, 7])
    assert (s.prompt_ids, s.response_ids, s.response_mask) == ([5, 6, 7], [7], [0])


def test_to_verl_messages() -> None:
    import base64

    url = "data:image/png;base64," + base64.b64encode(png()).decode()
    msgs, images = to_verl_messages(
        [
            {"role": "system", "content": "s"},
            {
                "role": "user",
                "content": [{"type": "text", "text": "t"}, {"type": "image_url", "image_url": {"url": url}}],
            },
        ]
    )
    assert msgs[1]["content"] == [{"type": "text", "text": "t"}, {"type": "image", "image": images[0]}]
    assert [im.size for im in images] == [(4, 3)]


def test_grpo_drop_env_advantage() -> None:
    torch = pytest.importorskip("torch")
    import numpy as np

    from reflexarc.rl.advantage import grpo_drop_env_advantage

    rewards = torch.tensor([1.0, 0.0, 0.5, 0.3, 1.0, 0.0, 0.0, 0.0]).unsqueeze(-1).repeat(1, 3)
    rewards[:, :2] = 0  # only the final token carries the reward
    mask = torch.ones(8, 3)
    mask[3] = 0  # one env failure in group a
    mask[[5, 6, 7]] = 0  # three of four episodes in group b are env failures (< G/2 left)
    index = np.array(["a", "a", "a", "a", "b", "b", "b", "b"])
    adv, _ = grpo_drop_env_advantage(rewards, mask, index)
    kept = torch.tensor([1.0, 0.0, 0.5])
    want = (kept - kept.mean()) / (kept.std() + 1e-6)
    assert adv[:3, 0] == pytest.approx(want.tolist(), abs=1e-5)
    assert adv[3].abs().sum() == 0, "env-failure sample must have zero advantage"
    assert adv[4:].abs().sum() == 0, "group with fewer than half valid samples is discarded"
