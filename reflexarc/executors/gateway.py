"""Executor Gateway：所有外部模型调用和执行器运行都经过这里。

- 限流：每个平台一个令牌桶，达到上限时排队等待，不直接报错
- 瞬时错误重试：只重试网络错误、429 和 5xx，默认最多 2 次
- 熔断：同一平台连续失败超过阈值后短路一段时间，返回 upstream_unavailable
- 计费：OpenRouter 读响应里的实际费用；其他平台按 token 数乘配置里的价目表
- 预算：每天的总花费有硬上限，超出后拒绝调用
- 超时：执行器运行按 deadline_s 取消，取消会顺着 gRPC 传到 envd，中断正在执行的 Step
"""

import asyncio
import datetime as dt
import logging
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import grpc
import yaml

from reflexarc import obs
from reflexarc.data.schema import Cost
from reflexarc.executors.base import ExecRequest, ExecResult, Executor
from reflexarc.rollout.env_client import EnvHandle, LeaseLostError

log = logging.getLogger(__name__)


class GatewayError(RuntimeError):
    error_code = "gateway_error"


class UpstreamUnavailableError(GatewayError):
    error_code = "upstream_unavailable"


class BudgetExceededError(GatewayError):
    error_code = "budget_exceeded"


class TransientError(RuntimeError):
    """可重试的上游错误：网络错误、429、5xx。"""


@dataclass(frozen=True)
class Platform:
    name: str
    base_url: str
    api_key_env: str
    # 请求速率上限（每秒）和突发容量
    rate_per_s: float = 5.0
    burst: int = 10
    # 实际费用是否从响应的 usage.cost 读取（OpenRouter）
    usage_cost: bool = False


@dataclass(frozen=True)
class Role:
    """一个调用角色（如 dom 执行器的 LLM）用哪个平台的哪个模型。"""

    name: str
    platform: str
    model: str
    # 每百万 token 的美元单价，平台不返回实际费用时用来计费
    price_in: float = 0.0
    price_out: float = 0.0
    extra_body: dict[str, Any] = field(default_factory=dict)
    # 视觉模型输出坐标的坐标系：uitars / norm1000 / pixel，非视觉角色留空
    coord: str = ""


@dataclass(frozen=True)
class GatewayConfig:
    platforms: dict[str, Platform]
    roles: dict[str, Role]
    daily_budget_usd: float = 20.0
    max_retries: int = 2
    breaker_threshold: int = 5
    breaker_cooldown_s: float = 30.0

    @classmethod
    def load(cls, path: str | Path) -> "GatewayConfig":
        raw = yaml.safe_load(Path(path).read_text())
        platforms = {k: Platform(name=k, **v) for k, v in raw["platforms"].items()}
        roles = {k: Role(name=k, **v) for k, v in raw["roles"].items()}
        for r in roles.values():
            if r.platform not in platforms:
                raise ValueError(f"role {r.name} uses unknown platform {r.platform}")
        opts = {
            k: raw[k]
            for k in ("daily_budget_usd", "max_retries", "breaker_threshold", "breaker_cooldown_s")
            if k in raw
        }
        return cls(platforms=platforms, roles=roles, **opts)


@dataclass
class ChatResult:
    text: str
    input_tokens: int
    output_tokens: int
    cost_usd: float
    latency_s: float
    # 平台返回的请求 id，用于和平台后台的账单对账
    request_id: str = ""

    def cost(self) -> Cost:
        return Cost(api_usd=self.cost_usd, input_tokens=self.input_tokens, output_tokens=self.output_tokens)


# 传输层：发出一次请求，返回 OpenAI 兼容的响应字典；可重试的错误抛 TransientError
Transport = Callable[[Platform, dict[str, Any]], Awaitable[dict[str, Any]]]
# System One 传输层：(平台, 模型, state, questions) -> SDK 的 SystemOneResponse
SystemOneTransport = Callable[[Platform, str, Any, dict[str, Any]], Awaitable[Any]]


class TokenBucket:
    def __init__(self, rate_per_s: float, burst: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.rate = rate_per_s
        self.capacity = float(burst)
        self.tokens = float(burst)
        self.clock = clock
        self.updated = clock()
        self.lock = asyncio.Lock()

    async def acquire(self) -> float:
        """取一个令牌，必要时排队；返回排队等待的秒数。"""
        waited = 0.0
        async with self.lock:
            while True:
                now = self.clock()
                self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
                self.updated = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return waited
                delay = (1 - self.tokens) / self.rate
                waited += delay
                await asyncio.sleep(delay)


class CircuitBreaker:
    def __init__(self, threshold: int, cooldown_s: float, clock: Callable[[], float] = time.monotonic) -> None:
        self.threshold = threshold
        self.cooldown = cooldown_s
        self.clock = clock
        self.failures = 0
        self.opened_at: float | None = None

    def allow(self) -> bool:
        if self.opened_at is None:
            return True
        # 冷却结束后放一个请求试探（半开）
        return self.clock() - self.opened_at >= self.cooldown

    def record(self, ok: bool) -> None:
        if ok:
            self.failures, self.opened_at = 0, None
            return
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = self.clock()


class Budget:
    """按自然日累计花费，超过上限后拒绝新调用。"""

    def __init__(self, daily_usd: float, today: Callable[[], dt.date] = dt.date.today) -> None:
        self.daily = daily_usd
        self.today = today
        self.day = today()
        self.spent = 0.0

    def _roll(self) -> None:
        if self.today() != self.day:
            self.day, self.spent = self.today(), 0.0

    def check(self) -> None:
        self._roll()
        if self.spent >= self.daily:
            raise BudgetExceededError(f"daily budget ${self.daily:.2f} exhausted (spent ${self.spent:.4f})")

    def add(self, usd: float) -> None:
        self._roll()
        self.spent += usd


class Gateway:
    def __init__(
        self,
        cfg: GatewayConfig,
        transport: Transport | None = None,
        system_one_transport: "SystemOneTransport | None" = None,
    ) -> None:
        self.cfg = cfg
        self.transport = transport or openai_transport
        self.system_one_transport = system_one_transport or typesafe_transport
        self.buckets = {p.name: TokenBucket(p.rate_per_s, p.burst) for p in cfg.platforms.values()}
        self.breakers = {
            p.name: CircuitBreaker(cfg.breaker_threshold, cfg.breaker_cooldown_s) for p in cfg.platforms.values()
        }
        self.budget = Budget(cfg.daily_budget_usd)
        self.queue_wait_s: dict[str, float] = {p: 0.0 for p in cfg.platforms}

    async def chat(
        self, role: str, messages: list[dict[str, Any]], max_tokens: int = 600, temperature: float = 0.0
    ) -> ChatResult:
        r = self.cfg.roles[role]
        platform = self.cfg.platforms[r.platform]
        payload = {"model": r.model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        payload.update(r.extra_body)
        if platform.usage_cost:
            payload["usage"] = {"include": True}

        async def send() -> ChatResult:
            start = time.monotonic()
            resp = await self.transport(platform, payload)
            return self._parse(r, platform, resp, time.monotonic() - start)

        return await self._guarded(role, send)

    async def system_one(self, role: str, state: Any, questions: dict[str, Any]) -> tuple[Any, ChatResult]:
        """调用 TypeSafe 的 System One（Jev）；返回 SDK 的响应和统一的用量记录（只按输入 token 计费）。"""
        r = self.cfg.roles[role]
        platform = self.cfg.platforms[r.platform]

        async def send() -> tuple[Any, ChatResult]:
            start = time.monotonic()
            resp = await self.system_one_transport(platform, r.model, state, questions)
            tin = int(resp.usage.input_tokens or 0)
            tout = int(getattr(resp.usage, "output_tokens", 0) or 0)
            usage = ChatResult(
                text="",
                input_tokens=tin,
                output_tokens=tout,
                cost_usd=tin / 1e6 * r.price_in + tout / 1e6 * r.price_out,
                latency_s=time.monotonic() - start,
            )
            return resp, usage

        return await self._guarded(role, send, cost_of=lambda x: x[1])

    async def _guarded(
        self, role: str, send: Callable[[], Awaitable[Any]], cost_of: Callable[[Any], ChatResult] | None = None
    ) -> Any:
        """统一的熔断、预算、限流、重试和计费；send 抛 TransientError 时重试。"""
        platform = self.cfg.platforms[self.cfg.roles[role].platform]
        breaker = self.breakers[platform.name]
        if not breaker.allow():
            raise UpstreamUnavailableError(f"{platform.name} circuit open")
        self.budget.check()
        attempt = 0
        while True:
            waited = await self.buckets[platform.name].acquire()
            self.queue_wait_s[platform.name] += waited
            obs.API_QUEUE_WAIT.labels(platform.name).observe(waited)
            try:
                out = await send()
            except TransientError as e:
                obs.API_CALLS.labels(platform.name, role, "transient_error").inc()
                breaker.record(False)
                attempt += 1
                if attempt > self.cfg.max_retries or not breaker.allow():
                    raise UpstreamUnavailableError(f"{platform.name}: {e}") from e
                log.warning("transient error from %s (attempt %d): %s", platform.name, attempt, e)
                await asyncio.sleep(min(2.0, 0.2 * 2**attempt))
                continue
            breaker.record(True)
            usage = cost_of(out) if cost_of else out
            self.budget.add(usage.cost_usd)
            obs.API_CALLS.labels(platform.name, role, "ok").inc()
            obs.API_COST.labels(role).inc(usage.cost_usd)
            obs.API_LATENCY.labels(role).observe(usage.latency_s)
            return out

    @staticmethod
    def _parse(role: Role, platform: Platform, resp: dict[str, Any], latency: float) -> ChatResult:
        usage = resp.get("usage") or {}
        tin, tout = int(usage.get("prompt_tokens", 0)), int(usage.get("completion_tokens", 0))
        cost = usage.get("cost") if platform.usage_cost else None
        if cost is None:
            cost = tin / 1e6 * role.price_in + tout / 1e6 * role.price_out
        text = (resp.get("choices") or [{}])[0].get("message", {}).get("content") or ""
        return ChatResult(
            text=text,
            input_tokens=tin,
            output_tokens=tout,
            cost_usd=float(cost),
            latency_s=latency,
            request_id=str(resp.get("id") or ""),
        )

    async def run(self, executor: Executor, req: ExecRequest, env: EnvHandle) -> ExecResult:
        """运行执行器：超时、上游不可用、超预算、环境失效都转成带 error_code 的结果，不向上抛。"""
        start = time.monotonic()
        try:
            async with asyncio.timeout(req.deadline_s):
                result = await executor.run(req, env)
        except TimeoutError:
            result = ExecResult(status="timeout", message=f"超过 {req.deadline_s:g}s 未完成")
        except GatewayError as e:
            result = ExecResult(status="error", message=str(e), error_code=e.error_code)
        except LeaseLostError as e:
            result = ExecResult(status="error", message=str(e), error_code="env_lost")
        except grpc.aio.AioRpcError as e:
            result = ExecResult(status="error", message=e.details() or "", error_code=f"env_{e.code().name.lower()}")
        result.latency_s = time.monotonic() - start
        obs.EXECUTOR_CALLS.labels(executor.name, result.error_code or result.status).inc()
        obs.EXECUTOR_LATENCY.labels(executor.name).observe(result.latency_s)
        return result


async def openai_transport(platform: Platform, payload: dict[str, Any]) -> dict[str, Any]:
    """用 openai SDK 调 OpenAI 兼容接口；网络错误、429、5xx 转成 TransientError。"""
    import openai

    client = _clients.get(platform.name)
    if client is None:
        key = os.environ.get(platform.api_key_env, "")
        if not key:
            raise GatewayError(f"environment variable {platform.api_key_env} is not set")
        # SDK 自己的重试关掉，统一由 Gateway 重试和计数
        client = openai.AsyncOpenAI(base_url=platform.base_url, api_key=key, max_retries=0, timeout=60)
        _clients[platform.name] = client
    body = dict(payload)
    std = {k: body.pop(k) for k in ("model", "messages", "max_tokens", "temperature")}
    try:
        resp = await client.chat.completions.create(**std, extra_body=body or None)
    except (openai.APIConnectionError, openai.APITimeoutError, openai.RateLimitError, openai.InternalServerError) as e:
        raise TransientError(str(e)) from e
    return resp.model_dump()


_clients: dict[str, Any] = {}


async def typesafe_transport(platform: Platform, model: str, state: Any, questions: dict[str, Any]) -> Any:
    """用官方 typesafe-sdk 调 System One；SDK 自己的重试关掉，统一由 Gateway 重试和计数。"""
    import typesafe_sdk as ts

    client = _clients.get(platform.name)
    if client is None:
        key = os.environ.get(platform.api_key_env, "")
        if not key:
            raise GatewayError(f"environment variable {platform.api_key_env} is not set")
        client = ts.AsyncTypeSafeClient(
            api_key=key, base_url=platform.base_url or None, retry=ts.RetryPolicy(max_retries=0), timeout=30
        )
        _clients[platform.name] = client
    try:
        return await client.system_one(state=state, questions=questions, model=model)
    except (
        ts.TypeSafeAPIConnectionError,
        ts.TypeSafeAPITimeoutError,
        ts.TypeSafeRateLimitError,
        ts.TypeSafeInternalServerError,
    ) as e:
        raise TransientError(str(e)) from e
