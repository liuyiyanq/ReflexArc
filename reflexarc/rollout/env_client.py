"""Async client for envd: EnvHandle wraps a single lease, auto-renews in the background, and guarantees release on exit.

Usage:
    async with EnvClient("127.0.0.1:50051") as client:
        async with client.env("shop.order.ship_by_no_001", seed=1) as env:
            obs = await env.observe()
            ...
Even if the trajectory coroutine is cancelled, the instance is released on exit without waiting for lease expiration.
"""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import grpc

from reflexarc.env.v1 import env_pb2 as pb
from reflexarc.env.v1 import env_pb2_grpc

log = logging.getLogger(__name__)

RELEASE_TIMEOUT_S = 10.0


class LeaseLostError(RuntimeError):
    """Lease is no longer valid (heartbeat failed or reclaimed by envd); the instance cannot be used."""


class EnvHandle:
    """A single environment lease: observation, action, and verification are invoked through it."""

    def __init__(self, stub: env_pb2_grpc.EnvServiceStub, resp: pb.ResetResponse, rpc_timeout: float) -> None:
        self._stub = stub
        self.env_id = resp.env_id
        self.cdp_url = resp.cdp_url
        self.lease_expires_at = resp.lease_expires_at.ToDatetime()
        self._timeout = rpc_timeout
        self._released = False
        self._lost: BaseException | None = None

    @property
    def released(self) -> bool:
        return self._released

    async def observe(self) -> pb.Observation:
        self._check()
        return await self._stub.Observe(pb.ObserveRequest(env_id=self.env_id), timeout=self._timeout)

    async def step(self, action: pb.Action) -> None:
        self._check()
        await self._stub.Step(pb.StepRequest(env_id=self.env_id, action=action), timeout=self._timeout)

    async def verify(self, answer: str = "") -> pb.VerifyResponse:
        self._check()
        return await self._stub.Verify(pb.VerifyRequest(env_id=self.env_id, answer=answer), timeout=self._timeout)

    async def heartbeat(self) -> None:
        self._check()
        resp = await self._stub.Heartbeat(pb.HeartbeatRequest(env_id=self.env_id), timeout=self._timeout)
        self.lease_expires_at = resp.lease_expires_at.ToDatetime()

    async def release(self) -> None:
        """Release the instance; safe to call repeatedly or after the lease has already expired."""
        if self._released:
            return
        self._released = True
        try:
            await self._stub.Release(pb.ReleaseRequest(env_id=self.env_id), timeout=RELEASE_TIMEOUT_S)
        except grpc.aio.AioRpcError as e:
            # NOT_FOUND means envd has already reclaimed this instance, which is not an error
            if e.code() != grpc.StatusCode.NOT_FOUND:
                log.warning("release %s failed: %s", self.env_id, e.details())

    def _check(self) -> None:
        if self._released:
            raise LeaseLostError(f"env {self.env_id} already released")
        if self._lost is not None:
            raise LeaseLostError(f"env {self.env_id} lease lost") from self._lost

    async def _heartbeat_loop(self, interval: float) -> None:
        while True:
            await asyncio.sleep(interval)
            try:
                await self.heartbeat()
            except grpc.aio.AioRpcError as e:
                if e.code() == grpc.StatusCode.NOT_FOUND:
                    self._lost = e
                    log.warning("lease %s lost: %s", self.env_id, e.details())
                    return
                # Retry transient errors on the next tick; lease TTL is much longer than the heartbeat interval
                log.warning("heartbeat %s failed: %s", self.env_id, e.details())


class EnvClient:
    """Holds a gRPC connection to envd."""

    def __init__(self, addr: str, rpc_timeout: float = 30.0, reset_timeout: float = 180.0) -> None:
        self._channel = grpc.aio.insecure_channel(addr, options=[("grpc.max_receive_message_length", 32 << 20)])
        self._stub = env_pb2_grpc.EnvServiceStub(self._channel)
        self._rpc_timeout = rpc_timeout
        self._reset_timeout = reset_timeout

    async def __aenter__(self) -> "EnvClient":
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.close()

    async def close(self) -> None:
        await self._channel.close()

    @asynccontextmanager
    async def env(self, task_id: str, seed: int, heartbeat_interval: float = 10.0) -> AsyncIterator[EnvHandle]:
        """Lease an instance and initialize it to the task start state; release on exit (including cancellation)."""
        resp = await self._stub.Reset(pb.ResetRequest(task_id=task_id, seed=seed), timeout=self._reset_timeout)
        handle = EnvHandle(self._stub, resp, self._rpc_timeout)
        beat = asyncio.create_task(handle._heartbeat_loop(heartbeat_interval), name=f"heartbeat-{handle.env_id}")
        try:
            yield handle
        finally:
            beat.cancel()
            with suppress(asyncio.CancelledError):
                await beat
            # Release even when the trajectory is cancelled; shield prevents release itself from being interrupted again
            await asyncio.shield(handle.release())
