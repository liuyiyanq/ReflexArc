import asyncio
import datetime as dt
import time

import pytest

from reflexarc.executors.base import ExecRequest, ExecResult, ExecutorCard
from reflexarc.executors.gateway import (
    Budget,
    BudgetExceededError,
    CircuitBreaker,
    Gateway,
    GatewayConfig,
    Platform,
    Role,
    TokenBucket,
    TransientError,
    UpstreamUnavailableError,
)
from reflexarc.rollout.env_client import LeaseLostError


def make_config(**kw) -> GatewayConfig:
    platforms = {
        "or": Platform(name="or", base_url="x", api_key_env="K", rate_per_s=1000, burst=1000, usage_cost=True),
        "cn": Platform(name="cn", base_url="y", api_key_env="K2", rate_per_s=1000, burst=1000),
    }
    roles = {
        "text": Role(name="text", platform="or", model="m1", extra_body={"reasoning": {"enabled": False}}),
        "cheap": Role(name="cheap", platform="cn", model="m2", price_in=1.0, price_out=2.0),
    }
    return GatewayConfig(platforms=platforms, roles=roles, **kw)


def response(text="ok", tin=1000, tout=100, cost=None) -> dict:
    usage = {"prompt_tokens": tin, "completion_tokens": tout}
    if cost is not None:
        usage["cost"] = cost
    return {"choices": [{"message": {"content": text}}], "usage": usage}


class FakeTransport:
    def __init__(self, outcomes) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[tuple[str, dict]] = []

    async def __call__(self, platform, payload):
        self.calls.append((platform.name, payload))
        out = self.outcomes.pop(0) if self.outcomes else response()
        if isinstance(out, Exception):
            raise out
        return out


def test_billing_and_payload() -> None:
    t = FakeTransport([response(cost=0.0123), response(tin=1_000_000, tout=500_000)])
    gw = Gateway(make_config(), t)

    async def go():
        a = await gw.chat("text", [{"role": "user", "content": "hi"}])
        b = await gw.chat("cheap", [{"role": "user", "content": "hi"}])
        return a, b

    a, b = asyncio.run(go())
    assert a.cost_usd == pytest.approx(0.0123), "OpenRouter uses actual cost from response"
    assert b.cost_usd == pytest.approx(1.0 + 1.0), "other platforms bill by price table: 1M*$1 + 0.5M*$2"
    assert t.calls[0][1]["reasoning"] == {"enabled": False}
    assert t.calls[0][1]["usage"] == {"include": True}
    assert "usage" not in t.calls[1][1]
    assert gw.budget.spent == pytest.approx(2.0123)


@pytest.mark.parametrize(
    "outcomes, want_calls, want_error",
    [
        ([TransientError("502"), TransientError("timeout"), response()], 3, None),
        ([TransientError("502")] * 3, 3, UpstreamUnavailableError),
        ([ValueError("400 bad request")], 1, ValueError),
    ],
)
def test_retry(outcomes, want_calls, want_error) -> None:
    t = FakeTransport(outcomes)
    gw = Gateway(make_config(max_retries=2, breaker_threshold=10), t)

    async def go():
        return await gw.chat("text", [])

    if want_error:
        with pytest.raises(want_error):
            asyncio.run(go())
    else:
        assert asyncio.run(go()).text == "ok"
    assert len(t.calls) == want_calls


def test_circuit_breaker_opens_and_recovers() -> None:
    t = FakeTransport([TransientError("down")] * 3 + [response()])
    gw = Gateway(make_config(max_retries=0, breaker_threshold=3, breaker_cooldown_s=0.2), t)

    async def go():
        for _ in range(3):
            with pytest.raises(UpstreamUnavailableError):
                await gw.chat("text", [])
        with pytest.raises(UpstreamUnavailableError, match="circuit open"):
            await gw.chat("text", [])
        assert len(t.calls) == 3, "no upstream calls while circuit is open"
        await asyncio.sleep(0.25)
        assert (await gw.chat("text", [])).text == "ok"
        assert gw.breakers["or"].failures == 0

    asyncio.run(go())


def test_breaker_unit() -> None:
    now = [0.0]
    b = CircuitBreaker(threshold=2, cooldown_s=10, clock=lambda: now[0])
    b.record(False)
    assert b.allow()
    b.record(False)
    assert not b.allow()
    now[0] = 10
    assert b.allow()
    b.record(True)
    assert b.allow() and b.opened_at is None


def test_budget() -> None:
    day = [dt.date(2026, 11, 17)]
    b = Budget(daily_usd=1.0, today=lambda: day[0])
    b.check()
    b.add(1.2)
    with pytest.raises(BudgetExceededError):
        b.check()
    day[0] = dt.date(2026, 11, 18)
    b.check()
    assert b.spent == 0


def test_budget_blocks_calls() -> None:
    t = FakeTransport([response(cost=0.6), response(cost=0.6)])
    gw = Gateway(make_config(daily_budget_usd=0.5), t)

    async def go():
        await gw.chat("text", [])
        with pytest.raises(BudgetExceededError):
            await gw.chat("text", [])

    asyncio.run(go())
    assert len(t.calls) == 1


def test_token_bucket_queues() -> None:
    bucket = TokenBucket(rate_per_s=20, burst=2)

    async def go():
        start = time.monotonic()
        waits = [await bucket.acquire() for _ in range(5)]
        return time.monotonic() - start, waits

    elapsed, waits = asyncio.run(go())
    assert elapsed >= 0.14, "queues at 20/s once burst capacity is exhausted"
    assert waits[:2] == [0, 0] and all(w > 0 for w in waits[2:])


class FakeExecutor:
    name = "fake"
    card = ExecutorCard(name="fake", description="test")

    def __init__(self, behavior) -> None:
        self.behavior = behavior

    async def run(self, req, env):
        return await self.behavior()


@pytest.mark.parametrize(
    "behavior, want_status, want_code",
    [
        (lambda: asyncio.sleep(0, ExecResult(status="claimed_done", message="Done")), "claimed_done", None),
        (lambda: asyncio.sleep(5), "timeout", None),
    ],
)
def test_run_executor(behavior, want_status, want_code) -> None:
    gw = Gateway(make_config(), FakeTransport([]))
    r = asyncio.run(gw.run(FakeExecutor(behavior), ExecRequest("Open orders", 5, deadline_s=0.2), env=None))
    assert r.status == want_status
    assert r.error_code == want_code
    assert r.latency_s < 1


@pytest.mark.parametrize(
    "exc, want_code",
    [
        (UpstreamUnavailableError("down"), "upstream_unavailable"),
        (BudgetExceededError("no money"), "budget_exceeded"),
        (LeaseLostError("gone"), "env_lost"),
    ],
)
def test_run_executor_errors(exc, want_code) -> None:
    async def boom():
        raise exc

    gw = Gateway(make_config(), FakeTransport([]))
    r = asyncio.run(gw.run(FakeExecutor(boom), ExecRequest("x", 1, 5), env=None))
    assert (r.status, r.error_code) == ("error", want_code)


def test_load_config(tmp_path) -> None:
    from pathlib import Path

    cfg = GatewayConfig.load(Path(__file__).resolve().parents[1] / "configs" / "models.yaml")
    assert cfg.roles["jev_text"].model == "z-ai/glm-5.3-flash"
    assert cfg.platforms["openrouter"].usage_cost
    bad = tmp_path / "bad.yaml"
    bad.write_text("platforms: {}\nroles: {x: {platform: nope, model: m}}\n")
    with pytest.raises(ValueError):
        GatewayConfig.load(bad)
