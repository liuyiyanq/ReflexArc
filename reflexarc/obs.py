"""rollout 进程的可观测性：Prometheus 指标和带 episode_id 的日志。

指标在模块加载时注册；脚本调用 start_metrics(port) 后由 Prometheus 抓取（见 deploy/prometheus）。
"""

import contextvars
import logging

from prometheus_client import Counter, Histogram, start_http_server

episode_id: contextvars.ContextVar[str] = contextvars.ContextVar("episode_id", default="-")

EXECUTOR_CALLS = Counter("reflexarc_executor_calls_total", "执行器调用次数", ["executor", "status"])
EXECUTOR_LATENCY = Histogram(
    "reflexarc_executor_latency_seconds",
    "单次执行器调用（一个子目标）的耗时",
    ["executor"],
    buckets=(1, 2, 5, 10, 20, 30, 60, 120, 180),
)
API_QUEUE_WAIT = Histogram(
    "reflexarc_api_queue_wait_seconds",
    "外部 API 调用在令牌桶限流处的排队时间",
    ["platform"],
    buckets=(0, 0.01, 0.05, 0.1, 0.5, 1, 2, 5, 10),
)
API_CALLS = Counter("reflexarc_api_calls_total", "外部 API 调用次数", ["platform", "role", "outcome"])
API_COST = Counter("reflexarc_api_cost_usd_total", "外部 API 花费（美元）", ["role"])
API_LATENCY = Histogram(
    "reflexarc_api_latency_seconds", "外部 API 单次调用耗时", ["role"], buckets=(0.2, 0.5, 1, 2, 5, 10, 30)
)
EPISODES = Counter("reflexarc_episodes_total", "完成的轨迹数", ["policy", "outcome"])


class EpisodeIDFilter(logging.Filter):
    """给每条日志带上当前协程的 episode_id，从任意一条日志都能回查到整条轨迹。"""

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
