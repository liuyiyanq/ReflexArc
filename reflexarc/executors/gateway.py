"""Executor Gateway: all external model calls and executor runs go through here.

- Rate limiting: one token bucket per platform; requests queue when exhausted instead of failing immediately
- Transient error retries: retries only network errors, 429, and 5xx (default up to 2 retries)
- Circuit breaker: short-circuits a platform after consecutive failures exceed threshold -> upstream_unavailable
- Billing: reads actual cost from OpenRouter responses; other platforms bill by tokens * configured prices
- Budget: hard daily spend cap; rejects new calls once exhausted
- Timeout: cancels executor runs at deadline_s, propagating cancellation over gRPC to abort in-flight envd Steps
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
    """Retryable upstream error: network errors, 429, 5xx."""


@dataclass(frozen=True)
class Platform:
    name: str
    base_url: str
    api_key_env: str
    # Request rate limit (per second) and burst capacity
    rate_per_s: float = 5.0
    burst: int = 10
    # Whether actual cost is read from usage.cost in the response (OpenRouter)
    usage_cost: bool = False


@dataclass(frozen=True)
class Role:
    """Which platform and model a calling role (e.g., the dom executor LLM) uses."""

    name: str
    platform: str
    model: str
    # USD price per million tokens, used for billing when the platform does not return actual cost
    price_in: float = 0.0
    price_out: float = 0.0
    extra_body: dict[str, Any] = field(default_factory=dict)
    # Coordinate system for vision models: uitars / norm1000 / pixel; empty for non-vision roles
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
    # Request ID returned by the platform, for reconciling against provider billing dashboards
    request_id: str = ""

    def cost(self) -> Cost:
        return Cost(api_usd=self.cost_usd, input_tokens=self.input_tokens, output_tokens=self.output_tokens)


# Transport layer: send one request and return an OpenAI-compatible response dict; raise TransientError if retryable
Transport = Callable[[Platform, dict[str, Any]], Awaitable[dict[str, Any]]]
# System One transport layer: (platform, model, state, questions) -> SDK SystemOneResponse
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
        """Acquire one token, queueing if needed; return seconds spent waiting."""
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
        # After cooldown expires, allow a probe request (half-open)
        return self.clock() - self.opened_at >= self.cooldown

    def record(self, ok: bool) -> None:
        if ok:
            self.failures, self.opened_at = 0, None
            return
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = self.clock()


class Budget:
    """Tracks cumulative spend per calendar day and rejects new calls once the cap is reached."""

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
        """Call TypeSafe System One (Jev); returns the SDK response and usage record (billed by input tokens only)."""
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
        """Unified circuit breaker, budget check, rate limit, retries, and billing; retries TransientError."""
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
        """Run an executor: convert timeouts, upstream/budget errors, and env loss into error_code results."""
        start = time.monotonic()
        try:
            async with asyncio.timeout(req.deadline_s):
                result = await executor.run(req, env)
        except TimeoutError:
            result = ExecResult(status="timeout", message=f"Did not complete within {req.deadline_s:g}s")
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
    """Call OpenAI-compatible APIs via the openai SDK; translate network errors, 429, and 5xx into TransientError."""
    import openai

    client = _clients.get(platform.name)
    if client is None:
        key = os.environ.get(platform.api_key_env, "")
        if not key:
            raise GatewayError(f"environment variable {platform.api_key_env} is not set")
        # Disable SDK-level retries so Gateway handles all retries and accounting centrally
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
    """Call System One via the official typesafe-sdk; disable SDK retries so Gateway handles retries and accounting."""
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
