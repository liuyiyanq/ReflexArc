"""envd 的异步客户端：EnvHandle 封装一次租用，后台自动续租，退出时保证归还。

用法：
    async with EnvClient("127.0.0.1:50051") as client:
        async with client.env("shop.order.ship_by_no_001", seed=1) as env:
            obs = await env.observe()
            ...
即使轨迹协程被取消，也会在退出时归还实例，不用等租约过期。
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
    """租约已经失效（心跳失败或被 envd 回收），实例不能再用。"""


class EnvHandle:
    """一次租用：观测、动作、判定都通过它调用。"""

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
        """归还实例；重复调用、租约已失效时都安全。"""
        if self._released:
            return
        self._released = True
        try:
            await self._stub.Release(pb.ReleaseRequest(env_id=self.env_id), timeout=RELEASE_TIMEOUT_S)
        except grpc.aio.AioRpcError as e:
            # NOT_FOUND 说明 envd 已经回收了这个实例，不算错误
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
                # 瞬时错误下一轮再续；租约 TTL 远大于心跳间隔
                log.warning("heartbeat %s failed: %s", self.env_id, e.details())


class EnvClient:
    """持有到 envd 的 gRPC 连接。"""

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
        """租一个实例并初始化到任务初态；退出（包括被取消）时归还。"""
        resp = await self._stub.Reset(pb.ResetRequest(task_id=task_id, seed=seed), timeout=self._reset_timeout)
        handle = EnvHandle(self._stub, resp, self._rpc_timeout)
        beat = asyncio.create_task(handle._heartbeat_loop(heartbeat_interval), name=f"heartbeat-{handle.env_id}")
        try:
            yield handle
        finally:
            beat.cancel()
            with suppress(asyncio.CancelledError):
                await beat
            # 轨迹被取消时也要归还；shield 防止归还本身被再次取消打断
            await asyncio.shield(handle.release())
