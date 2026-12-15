"""Dataset versioning: immutable manifests keyed by content hash; training loads data strictly by version.

A manifest records the source Parquet directory, filter predicate, episode list with per-episode content hashes,
and the code commits and environment versions present. Identical inputs (same episodes and filter) yield the
same version ID; loading verifies content hashes and fails if the source data was modified.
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
    """Select episodes matching `where` from a compacted Parquet directory, write the manifest, and return it."""
    rows = connect(source).sql(f"SELECT episode_id, raw FROM episodes WHERE {where} ORDER BY episode_id").fetchall()
    if not rows:
        raise ValueError(f"Filter {where!r} matched no episodes")
    episodes = {eid: content_hash(raw) for eid, raw in rows}
    parsed = [Episode.model_validate_json(raw) for _, raw in rows]
    body = {
        "source": source.resolve().as_posix(),
        "where": where,
        "episodes": episodes,
        "code_commits": sorted({e.code_commit for e in parsed}),
        "env_versions": sorted({e.env_version for e in parsed}),
    }
    # Version ID depends only on the selected episodes, their contents, and the filter, not on the source path
    key = json.dumps({k: body[k] for k in ("where", "episodes")}, sort_keys=True, ensure_ascii=False)
    m = Manifest(version="ds-" + hashlib.sha256(key.encode()).hexdigest()[:12], **body)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{m.version}.json"
    if path.exists() and json.loads(path.read_text())["episodes"] != m.episodes:
        raise RuntimeError(f"{path} already exists with different contents")
    path.write_text(m.to_json())
    return m


def read_manifest(version: str, root: Path = DEFAULT_ROOT) -> Manifest:
    return Manifest(**json.loads((root / f"{version}.json").read_text()))


def load(version: str, root: Path = DEFAULT_ROOT) -> list[Episode]:
    """Load episodes by dataset version and verify each episode's content hash."""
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
        raise RuntimeError(f"Dataset {version} is missing {len(missing)} episodes, e.g. {missing[0]}")
    changed = [i for i in ids if content_hash(got[i]) != m.episodes[i]]
    if changed:
        raise RuntimeError(f"Dataset {version} has {len(changed)} modified episodes, e.g. {changed[0]}")
    return [Episode.model_validate_json(got[i]) for i in ids]
