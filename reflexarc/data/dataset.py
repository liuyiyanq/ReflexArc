"""数据集版本：不可变的 manifest，以内容哈希作为版本号；训练只凭版本号加载数据。

manifest 记录来源 Parquet、筛选条件、episode 列表及每条轨迹的内容哈希、轨迹来自哪些代码 commit 和环境版本。
同样的输入（同一批轨迹、同一个筛选条件）生成的版本号相同；加载时校验内容哈希，源数据被改动会报错。
"""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from reflexarc.data.pipeline import connect
from reflexarc.data.schema import Episode

DEFAULT_ROOT = Path(__file__).resolve().parents[2] / "datasets"


@dataclass(frozen=True)
class Manifest:
    version: str
    source: str
    where: str
    episodes: dict[str, str]
    code_commits: list[str]
    env_versions: list[str]

    def to_json(self) -> str:
        return json.dumps(self.__dict__, ensure_ascii=False, indent=2, sort_keys=True)


def content_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def create(source: Path, where: str = "TRUE", root: Path = DEFAULT_ROOT) -> Manifest:
    """从 compact 产出的 Parquet 目录按条件选出轨迹，写入 manifest，返回它。"""
    rows = connect(source).sql(f"SELECT episode_id, raw FROM episodes WHERE {where} ORDER BY episode_id").fetchall()
    if not rows:
        raise ValueError(f"筛选条件 {where!r} 没有选中任何轨迹")
    episodes = {eid: content_hash(raw) for eid, raw in rows}
    parsed = [Episode.model_validate_json(raw) for _, raw in rows]
    body = {
        "source": source.resolve().as_posix(),
        "where": where,
        "episodes": episodes,
        "code_commits": sorted({e.code_commit for e in parsed}),
        "env_versions": sorted({e.env_version for e in parsed}),
    }
    # 版本号只取决于选中了哪些轨迹、它们的内容和筛选条件，与来源路径无关
    key = json.dumps({k: body[k] for k in ("where", "episodes")}, sort_keys=True, ensure_ascii=False)
    m = Manifest(version="ds-" + hashlib.sha256(key.encode()).hexdigest()[:12], **body)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{m.version}.json"
    if path.exists() and json.loads(path.read_text())["episodes"] != m.episodes:
        raise RuntimeError(f"{path} 已存在且内容不同")
    path.write_text(m.to_json())
    return m


def read_manifest(version: str, root: Path = DEFAULT_ROOT) -> Manifest:
    return Manifest(**json.loads((root / f"{version}.json").read_text()))


def load(version: str, root: Path = DEFAULT_ROOT) -> list[Episode]:
    """按版本号加载轨迹，并校验每条轨迹的内容哈希。"""
    m = read_manifest(version, root)
    ids = sorted(m.episodes)
    con = connect(Path(m.source))
    con.execute("CREATE TEMP TABLE wanted(id VARCHAR)")
    con.executemany("INSERT INTO wanted VALUES (?)", [(i,) for i in ids])
    rows = con.sql(
        "SELECT e.episode_id, e.raw FROM episodes e JOIN wanted w ON e.episode_id = w.id ORDER BY 1"
    ).fetchall()
    got = {eid: raw for eid, raw in rows}
    missing = [i for i in ids if i not in got]
    if missing:
        raise RuntimeError(f"数据集 {version} 缺少 {len(missing)} 条轨迹，如 {missing[0]}")
    changed = [i for i in ids if content_hash(got[i]) != m.episodes[i]]
    if changed:
        raise RuntimeError(f"数据集 {version} 有 {len(changed)} 条轨迹内容被改动，如 {changed[0]}")
    return [Episode.model_validate_json(got[i]) for i in ids]
