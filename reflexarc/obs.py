"""Observability for rollout processes: Prometheus metrics and episode_id-tagged logging.

Metrics are registered at module import time; once a script calls start_metrics(port),
Prometheus scrapes them (see deploy/prometheus).
"""

import contextvars
import logging

from prometheus_client import Counter, Histogram, start_http_server

episode_id: contextvars.ContextVar[str] = contextvars.ContextVar("episode_id", default="-")

EXECUTOR_CALLS = Counter("reflexarc_executor_calls_total", "Total executor calls", ["executor", "status"])
EXECUTOR_LATENCY = Histogram(
    "reflexarc_executor_latency_seconds",
    "Latency of a single executor call (one subgoal)",
    ["executor"],
    buckets=(1, 2, 5, 10, 20, 30, 60, 120, 180),
)
API_QUEUE_WAIT = Histogram(
    "reflexarc_api_queue_wait_seconds",
    "Queue wait time for external API calls at the token-bucket rate limiter",
    ["platform"],
    buckets=(0, 0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10),
)
API_CALLS = Counter("reflexarc_api_calls_total", "Total external API calls", ["platform", "role", "outcome"])
API_COST = Counter("reflexarc_api_cost_usd_total", "External API spend in USD", ["role"])
API_LATENCY = Histogram(
    "reflexarc_api_latency_seconds",
    "Latency of a single external API call",
    ["role"],
    buckets=(0.2, 0.5, 1, 2, 5, 10, 30),
)
EPISODES = Counter("reflexarc_episodes_total", "Completed episodes", ["policy", "outcome"])


class EpisodeIDFilter(logging.Filter):
    """Attach the current coroutine's episode_id to every log record so any log can be traced back to its episode."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.episode_id = episode_id.get()
        return True


def setup_logging(level: int = logging.WARNING) -> None:
    handler = logging.StreamHandler()
    handler.addFilter(EpisodeIDFilter())
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s [%(episode_id)s] %(name)s: %(message)s"))
    logging.basicConfig(level=level, handlers=[handler], force=True)


def start_metrics(port: int) -> None:
    if port:
        start_http_server(port, addr="127.0.0.1")
