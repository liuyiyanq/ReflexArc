"""轨迹数据管线：脱敏、去重、压成 Parquet，并提供 DuckDB 查询入口。

- 脱敏：删除执行器日志里的 API key、Authorization 请求头和 cookie；fixture 数据都是合成的，这一步主要防凭据泄漏
- 去重：同一 (task_id, seed) 下动作序列相同的轨迹只保留一条（用于 SFT 和 Verifier 训练；RL 训练不去重）
- 压缩：episodes / turns 两张表写成 Parquet，原始轨迹 JSON 也存一列，方便回查
"""

import hashlib
import json
import os
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from reflexarc.data.schema import Episode

REDACTED = "[REDACTED]"
# 常见凭据格式：OpenAI / OpenRouter 风格的 key、Bearer token、Authorization / Cookie 请求头
SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{16,}"),
    re.compile(r"(?i)(authorization|cookie|set-cookie|x-api-key)\s*[:=]\s*[^\s,;\"']+"),
]
# 环境变量里名字像密钥的值，按原文替换（比如 TypeSafe 的 key 没有固定前缀）
SECRET_ENV = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD)$")


def secret_values(env: dict[str, str] | None = None) -> list[str]:
    env = os.environ if env is None else env
    return sorted({v for k, v in env.items() if SECRET_ENV.search(k) and len(v) >= 8}, key=len, reverse=True)


def redact_text(s: str, secrets: list[str]) -> str:
    for v in secrets:
        s = s.replace(v, REDACTED)
    for p in SECRET_PATTERNS:
        s = p.sub(REDACTED, s)
    return s


def redact(obj: Any, secrets: list[str]) -> Any:
    if isinstance(obj, str):
        return redact_text(obj, secrets)
    if isinstance(obj, list):
        return [redact(v, secrets) for v in obj]
    if isinstance(obj, dict):
        return {k: redact(v, secrets) for k, v in obj.items()}
    return obj


def redact_episode(ep: Episode, secrets: list[str]) -> Episode:
    return Episode.model_validate(redact(ep.model_dump(mode="json"), secrets))


def action_signature(ep: Episode) -> str:
    """动作序列的哈希：每回合的 Planner 动作，加上执行器实际执行的原子动作。"""
    seq = []
    for t in ep.turns:
        steps = [(s.action, s.target, s.x, s.y, s.text) for s in t.exec_call.steps] if t.exec_call else []
        seq.append([t.action or t.raw_action, steps])
    return hashlib.sha256(json.dumps(seq, ensure_ascii=False, sort_keys=True, default=str).encode()).hexdigest()


def dedupe(episodes: Iterable[Episode]) -> Iterator[Episode]:
    seen: set[tuple[str, int, str]] = set()
    for ep in episodes:
        key = (ep.task_id, ep.seed, action_signature(ep))
        if key not in seen:
            seen.add(key)
            yield ep


def to_tables(episodes: list[Episode]) -> tuple[pa.Table, pa.Table]:
    ep_rows, turn_rows = [], []
    for ep in episodes:
        cost = sum(t.cost_usd + (t.exec_call.cost.api_usd if t.exec_call else 0) for t in ep.turns)
        ep_rows.append(
            {
                "episode_id": ep.episode_id,
                "task_id": ep.task_id,
                "app": ep.task_id.split(".")[0],
                "seed": ep.seed,
                "split": ep.split,
                "env_version": ep.env_version,
                "code_commit": ep.code_commit,
                "policy": ep.model_ckpt,
                "success": ep.success,
                "failure_category": ep.failure.category if ep.failure else None,
                "failure_reason": ep.failure.reason if ep.failure else None,
                "turns": len(ep.turns),
                "cost_usd": cost,
                "wall_s": ep.reward.get("wall_s"),
                "reset_s": ep.reward.get("reset_s"),
                "action_sig": action_signature(ep),
                "raw": ep.model_dump_json(),
            }
        )
        for i, t in enumerate(ep.turns):
            c = t.exec_call
            turn_rows.append(
                {
                    "episode_id": ep.episode_id,
                    "turn": i,
                    "action": (t.action or {}).get("action") if t.action else "invalid",
                    "executor": c.executor if c else None,
                    "subgoal": c.subgoal if c else None,
                    "status": c.status if c else None,
                    "error_code": c.error_code if c else None,
                    "steps": len(c.steps) if c else 0,
                    "latency_s": c.latency_s if c else None,
                    "cost_usd": (c.cost.api_usd if c else 0) + t.cost_usd,
                    "p_done": t.verifier.p_done if t.verifier else None,
                    "observation_ref": t.observation_ref,
                }
            )
    return pa.Table.from_pylist(ep_rows), pa.Table.from_pylist(turn_rows)


def compact(
    src: Iterable[Episode], out_dir: Path, secrets: list[str] | None = None, dedup: bool = True
) -> dict[str, int]:
    """脱敏、（可选）去重后写成 out_dir/episodes.parquet 和 out_dir/turns.parquet。"""
    secrets = secret_values() if secrets is None else secrets
    cleaned = [redact_episode(ep, secrets) for ep in src]
    kept = list(dedupe(cleaned)) if dedup else cleaned
    out_dir.mkdir(parents=True, exist_ok=True)
    episodes, turns = to_tables(kept)
    pq.write_table(episodes, out_dir / "episodes.parquet", compression="zstd")
    pq.write_table(turns, out_dir / "turns.parquet", compression="zstd")
    return {"input": len(cleaned), "kept": len(kept), "turns": turns.num_rows}


def connect(data_dir: Path) -> duckdb.DuckDBPyConnection:
    """DuckDB 查询入口：data_dir 下的 episodes.parquet / turns.parquet 注册为同名视图。"""
    con = duckdb.connect()
    for name in ("episodes", "turns"):
        path = data_dir / f"{name}.parquet"
        if path.exists():
            con.execute(f"CREATE VIEW {name} AS SELECT * FROM read_parquet('{path.as_posix()}')")
    return con
