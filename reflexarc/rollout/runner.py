"""Concurrent runner: executes trajectories in batches over (task x seed) with at most concurrency active at once."""

import asyncio
import logging
from collections.abc import Callable, Iterable

from reflexarc.data.schema import Episode
from reflexarc.data.tasks import TaskSpec
from reflexarc.rollout.loop import AgentLoop

log = logging.getLogger(__name__)


async def run_batch(
    loop: AgentLoop,
    jobs: Iterable[tuple[TaskSpec, int]],
    concurrency: int,
    on_done: Callable[[Episode], None] | None = None,
) -> list[Episode]:
    sem = asyncio.Semaphore(concurrency)
    episodes: list[Episode] = []

    async def one(task: TaskSpec, seed: int) -> None:
        async with sem:
            ep = await loop.run(task, seed)
            episodes.append(ep)
            if on_done is not None:
                on_done(ep)

    await asyncio.gather(*(one(t, s) for t, s in jobs))
    return episodes
