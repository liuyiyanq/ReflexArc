import asyncio
import logging

from prometheus_client import REGISTRY

from reflexarc import obs
from reflexarc.executors.base import ExecResult, ExecutorCard
from reflexarc.executors.gateway import Gateway, GatewayConfig


def test_log_records_carry_episode_id(caplog) -> None:
    logger = logging.getLogger("test.obs")
    logger.addFilter(obs.EpisodeIDFilter())

    async def episode(eid: str) -> str:
        obs.episode_id.set(eid)
        await asyncio.sleep(0)
        with caplog.at_level(logging.WARNING, logger="test.obs"):
            logger.warning("step failed")
        return caplog.records[-1].episode_id

    async def both():
        return await asyncio.gather(episode("ep-a"), episode("ep-b"))

    assert sorted(asyncio.run(both())) == ["ep-a", "ep-b"], "concurrent episodes each carry their own episode_id"


class Done:
    name = "obs_test_exec"
    card = ExecutorCard(name="obs_test_exec", description="")

    async def run(self, req, env):
        return ExecResult(status="claimed_done")


def test_executor_metrics() -> None:
    def value() -> float:
        v = REGISTRY.get_sample_value(
            "reflexarc_executor_calls_total", {"executor": "obs_test_exec", "status": "claimed_done"}
        )
        return v or 0.0

    before = value()
    gw = Gateway(GatewayConfig(platforms={}, roles={}))
    from reflexarc.executors.base import ExecRequest

    asyncio.run(gw.run(Done(), ExecRequest("x", 1, 5), env=None))
    assert value() == before + 1
    count = REGISTRY.get_sample_value("reflexarc_executor_latency_seconds_count", {"executor": "obs_test_exec"})
    assert count and count >= 1
