import asyncio
import time

import grpc
import pytest

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc
from reflexarc.rollout.env_client import EnvClient, LeaseLostError


class FakeEnv(env_pb2_grpc.EnvServiceServicer):
    """Fake envd recording calls; returns NOT_FOUND after lose_after heartbeats to simulate lease reclamation."""

    def __init__(self, lose_after: int | None = None) -> None:
        self.calls: list[str] = []
        self.heartbeats = 0
        self.released: list[tuple[str, float]] = []
        self.lose_after = lose_after
        self.leased: set[str] = set()

    async def Reset(self, request, context):  # noqa: N802
        env_id = f"shop-1-{len(self.calls) + 1}"
        self.calls.append("Reset")
        self.leased.add(env_id)
        return pb.ResetResponse(env_id=env_id, cdp_url="ws://127.0.0.1:1/devtools/browser/x")

    async def Observe(self, request, context):  # noqa: N802
        self.calls.append("Observe")
        await self._require(request.env_id, context)
        return pb.Observation(url="http://app/orders")

    async def Heartbeat(self, request, context):  # noqa: N802
        self.heartbeats += 1
        if self.lose_after is not None and self.heartbeats > self.lose_after:
            self.leased.discard(request.env_id)
        await self._require(request.env_id, context)
        return pb.HeartbeatResponse()

    async def Release(self, request, context):  # noqa: N802
        self.calls.append("Release")
        self.released.append((request.env_id, time.monotonic()))
        await self._require(request.env_id, context)
        self.leased.discard(request.env_id)
        return pb.ReleaseResponse()

    async def _require(self, env_id: str, context) -> None:
        if env_id not in self.leased:
            await context.abort(grpc.StatusCode.NOT_FOUND, "env not found")


async def with_server(fake: FakeEnv, body) -> None:
    server = grpc.aio.server()
    env_pb2_grpc.add_EnvServiceServicer_to_server(fake, server)
    port = server.add_insecure_port("127.0.0.1:0")
    await server.start()
    try:
        async with EnvClient(f"127.0.0.1:{port}") as client:
            await body(client)
    finally:
        await server.stop(None)


def test_cancelled_trajectory_releases_immediately() -> None:
    fake = FakeEnv()

    async def body(client: EnvClient) -> None:
        started = asyncio.Event()

        async def trajectory() -> None:
            async with client.env("shop.order.ship_by_no_001", seed=1) as env:
                await env.observe()
                started.set()
                await asyncio.sleep(3600)

        task = asyncio.create_task(trajectory())
        await started.wait()
        cancelled_at = time.monotonic()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert [e for e, _ in fake.released] == ["shop-1-1"]
        assert fake.released[0][1] - cancelled_at < 1.0
        assert not fake.leased

    asyncio.run(with_server(fake, body))


def test_heartbeat_and_release_on_exit() -> None:
    fake = FakeEnv()

    async def body(client: EnvClient) -> None:
        async with client.env("t", seed=1, heartbeat_interval=0.05) as env:
            await asyncio.sleep(0.3)
        assert fake.heartbeats >= 3
        assert env.released
        assert fake.calls[-1] == "Release"
        beats = fake.heartbeats
        await asyncio.sleep(0.2)
        assert fake.heartbeats == beats, "no further heartbeats after exit"
        with pytest.raises(LeaseLostError):
            await env.observe()

    asyncio.run(with_server(fake, body))


def test_release_on_exception() -> None:
    fake = FakeEnv()

    async def body(client: EnvClient) -> None:
        with pytest.raises(ValueError):
            async with client.env("t", seed=1):
                raise ValueError("planner crashed")
        assert len(fake.released) == 1

    asyncio.run(with_server(fake, body))


def test_lease_lost_after_heartbeat_not_found() -> None:
    fake = FakeEnv(lose_after=1)

    async def body(client: EnvClient) -> None:
        async with client.env("t", seed=1, heartbeat_interval=0.05) as env:
            await asyncio.sleep(0.3)
            with pytest.raises(LeaseLostError):
                await env.observe()
        # Lease was already reclaimed; NOT_FOUND from Release should not raise
        assert len(fake.released) == 1

    asyncio.run(with_server(fake, body))


def test_release_is_idempotent() -> None:
    fake = FakeEnv()

    async def body(client: EnvClient) -> None:
        async with client.env("t", seed=1) as env:
            await env.release()
            await env.release()
        assert len(fake.released) == 1

    asyncio.run(with_server(fake, body))
